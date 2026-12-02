import pytest

import app.seats
from helpers import block, get_block, hold_seats


def count_rows(db):
    return db.execute("SELECT count(*) FROM seat_block").fetchone()[0]


def test_put_creates_blocks_and_get_returns_them(client):
    response = client.put("/seat-blocks", json={"blocks": [block(), block("6H200", sold=0)]})

    assert response.status_code == 200
    assert response.json() == {"received": 2}
    got = get_block(client)
    assert got.status_code == 200
    assert got.json() == {
        "flight_number": "6H123",
        "direction": "D",
        "airport_code": "ATH",
        "scheduled_time": "2026-12-08T08:30:00Z",
        "total": 20,
        "sold": 7,
        "held": 0,
        "free": 13,
        "cancelled": False,
    }


def test_same_put_twice_gives_the_same_rows(client, db):
    body = {"blocks": [block(), block("6H200")]}

    client.put("/seat-blocks", json=body)
    client.put("/seat-blocks", json=body)

    assert count_rows(db) == 2


def test_later_put_overwrites_with_absolute_numbers(client):
    client.put("/seat-blocks", json={"blocks": [block(sold=7)]})

    client.put("/seat-blocks", json={"blocks": [block(sold=3)]})

    assert get_block(client).json()["sold"] == 3
    assert get_block(client).json()["free"] == 17


def test_israel_offset_in_put_is_read_back_in_utc(client):
    client.put("/seat-blocks", json={"blocks": [block(when="2026-12-08T10:30:00+02:00")]})

    got = get_block(client, when="2026-12-08T08:30:00Z")

    assert got.status_code == 200
    assert got.json()["scheduled_time"] == "2026-12-08T08:30:00Z"


def test_same_instant_in_two_offsets_is_one_block(client, db):
    body = {"blocks": [block(when="2026-12-08T10:30:00+02:00")]}
    client.put("/seat-blocks", json=body)

    client.put("/seat-blocks", json={"blocks": [block(when="2026-12-08T08:30:00Z", sold=1)]})

    assert count_rows(db) == 1


def test_put_keeps_the_held_seats(client):
    client.put("/seat-blocks", json={"blocks": [block(total=20, sold=7)]})
    hold_seats(client, 5)

    client.put("/seat-blocks", json={"blocks": [block(total=20, sold=8)]})

    got = get_block(client).json()
    assert got["held"] == 5
    assert got["sold"] == 8
    assert got["free"] == 7  # 20 - 8 - 5


def test_put_that_leaves_no_room_for_the_held_seats_is_409(client):
    client.put("/seat-blocks", json={"blocks": [block(total=20, sold=7)]})
    hold_seats(client, 5)

    response = client.put("/seat-blocks", json={"blocks": [block(total=20, sold=16)]})  # 16 + 5 > 20

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "conflict"
    assert set(error) == {"code", "message", "details", "request_id"}
    assert get_block(client).json()["sold"] == 7  # nothing changed


def test_put_409_saves_none_of_the_blocks(client):
    client.put("/seat-blocks", json={"blocks": [block(total=20, sold=7)]})
    hold_seats(client, 5)
    body = {"blocks": [block("6H200", total=20, sold=1), block(total=20, sold=16)]}  # the second one fails

    assert client.put("/seat-blocks", json=body).status_code == 409

    assert get_block(client, number="6H200").status_code == 404  # all or nothing


def test_new_block_starts_with_nothing_held(client):
    client.put("/seat-blocks", json={"blocks": [block()]})

    assert get_block(client).json()["held"] == 0


def test_unknown_flight_is_404_in_the_error_shape(client):
    response = get_block(client, number="6H999")

    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "not_found"
    assert set(error) == {"code", "message", "details", "request_id"}


@pytest.mark.parametrize(
    "bad",
    [
        block(total=20, sold=21),
        block(sold=-1),
        block(total=0, sold=0),
        block(direction="X"),
        block(when="2026-12-08T08:30:00"),  # naive datetime
        block(number=""),
    ],
)
def test_bad_block_is_422_in_the_error_shape(client, db, bad):
    response = client.put("/seat-blocks", json={"blocks": [bad]})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert count_rows(db) == 0


def test_duplicate_flight_in_one_request_is_422(client, db):
    response = client.put("/seat-blocks", json={"blocks": [block(), block(sold=1)]})

    assert response.status_code == 422
    assert count_rows(db) == 0


def test_same_flight_in_two_offsets_in_one_request_is_422(client):
    body = {"blocks": [block(when="2026-12-08T10:30:00+02:00"), block(when="2026-12-08T08:30:00Z")]}

    assert client.put("/seat-blocks", json=body).status_code == 422


def test_get_with_naive_datetime_is_422(client):
    response = get_block(client, when="2026-12-08T08:30:00")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_get_with_missing_parameter_is_422(client):
    response = client.get("/seat-blocks", params={"flight_number": "6H123"})

    assert response.status_code == 422


def test_nothing_is_saved_when_the_database_fails_on_the_second_block(client, db, monkeypatch):
    # The first block is written, then the database fails on the second one:
    # the first one must be rolled back too (all or nothing).
    original = app.seats.connect

    def failing_connect():
        conn = original()
        real_execute = conn.execute
        inserts = []

        def execute(query, params=None, **kw):
            if "INSERT INTO seat_block" in str(query):
                inserts.append(1)
                if len(inserts) == 2:
                    raise RuntimeError("database failed on the second block")
            return real_execute(query, params, **kw)

        conn.execute = execute
        return conn

    monkeypatch.setattr(app.seats, "connect", failing_connect)

    with pytest.raises(RuntimeError):
        client.put("/seat-blocks", json={"blocks": [block(), block("6H200")]})

    assert count_rows(db) == 0
