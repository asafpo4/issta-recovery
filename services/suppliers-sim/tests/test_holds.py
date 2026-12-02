import pytest

from helpers import block, get_block, hold_body, hold_seats

ERROR_KEYS = {"code", "message", "details", "request_id"}


def seats(client, **kw):
    """The seat numbers of the default flight, as (total, sold, held, free)."""
    got = get_block(client, **kw).json()
    return got["total"], got["sold"], got["held"], got["free"]


def count_holds(db):
    return db.execute("SELECT count(*) FROM seat_hold").fetchone()[0]


@pytest.fixture
def flight(client):
    """One block: total 20, sold 7, so 13 seats are free."""
    client.put("/seat-blocks", json={"blocks": [block(total=20, sold=7)]})
    return client


def test_create_hold_returns_201_and_takes_the_seats(flight):
    response = hold_seats(flight, 3)

    assert response.status_code == 201
    body = response.json()
    assert body["id"] > 0
    assert body["case_id"] == "case-1"
    assert body["flight_number"] == "6H123"
    assert body["direction"] == "D"
    assert body["scheduled_time"] == "2026-12-08T08:30:00Z"
    assert body["passengers"] == 3
    assert body["status"] == "HELD"
    assert body["expires_at"] == "2026-12-09T08:30:00Z"
    assert seats(flight) == (20, 7, 3, 10)


def test_same_key_again_returns_the_same_hold_and_changes_nothing(flight, db):
    first = hold_seats(flight, 3)

    second = hold_seats(flight, 3)

    assert second.status_code == 200
    assert second.json() == first.json()
    assert count_holds(db) == 1
    assert seats(flight) == (20, 7, 3, 10)  # the 3 seats are counted once


def test_same_key_with_other_passengers_returns_the_existing_hold(flight):
    first = hold_seats(flight, 3)

    second = hold_seats(flight, 8)

    assert second.status_code == 200
    assert second.json() == first.json()
    assert second.json()["passengers"] == 3
    assert seats(flight) == (20, 7, 3, 10)


def test_other_case_on_the_same_flight_is_another_hold(flight):
    first = hold_seats(flight, 3, case_id="case-1")

    second = hold_seats(flight, 2, case_id="case-2")

    assert second.status_code == 201
    assert second.json()["id"] != first.json()["id"]
    assert seats(flight) == (20, 7, 5, 8)


def test_same_case_on_another_flight_is_another_hold(flight):
    flight.put("/seat-blocks", json={"blocks": [block("6H200", total=20, sold=0)]})
    first = hold_seats(flight, 3)

    second = hold_seats(flight, 3, number="6H200")

    assert second.status_code == 201
    assert second.json()["id"] != first.json()["id"]


def test_same_flight_in_israel_time_finds_the_block(flight):
    response = hold_seats(flight, 2, when="2026-12-08T10:30:00+02:00")

    assert response.status_code == 201
    assert response.json()["scheduled_time"] == "2026-12-08T08:30:00Z"


def test_holding_exactly_the_free_seats_works(flight):
    response = hold_seats(flight, 13)

    assert response.status_code == 201
    assert seats(flight) == (20, 7, 13, 0)


def test_one_seat_too_many_is_409_and_nothing_is_saved(flight, db):
    response = hold_seats(flight, 14)

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "conflict"
    assert set(error) == ERROR_KEYS
    assert count_holds(db) == 0  # the hold row was undone too
    assert seats(flight) == (20, 7, 0, 13)


def test_second_hold_for_the_last_seats_is_409(flight):
    assert hold_seats(flight, 10, case_id="case-1").status_code == 201

    response = hold_seats(flight, 4, case_id="case-2")  # only 3 are free

    assert response.status_code == 409
    assert seats(flight) == (20, 7, 10, 3)


def test_hold_on_unknown_flight_is_404(client):
    response = hold_seats(client, 2, number="6H999")

    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "not_found"
    assert set(error) == ERROR_KEYS


@pytest.mark.parametrize(
    "bad",
    [
        hold_body(0),
        hold_body(-1),
        hold_body(2, case_id=""),
        hold_body(2, direction="X"),
        hold_body(2, when="2026-12-08T08:30:00"),  # naive time
        hold_body(2, expires_at="2026-12-09T08:30:00"),  # naive time
    ],
)
def test_bad_hold_is_422_and_nothing_is_saved(flight, db, bad):
    response = flight.post("/seat-holds", json=bad)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert count_holds(db) == 0


def test_hold_with_missing_field_is_422(flight):
    body = hold_body(2)
    del body["expires_at"]

    assert flight.post("/seat-holds", json=body).status_code == 422


def test_confirm_moves_held_seats_to_sold(flight):
    hold_id = hold_seats(flight, 3).json()["id"]

    response = flight.post(f"/seat-holds/{hold_id}/confirm")

    assert response.status_code == 200
    assert response.json()["status"] == "CONFIRMED"
    assert response.json()["id"] == hold_id
    assert seats(flight) == (20, 10, 0, 10)  # sold 7 -> 10, held 3 -> 0, free is the same


def test_confirm_twice_is_safe(flight):
    hold_id = hold_seats(flight, 3).json()["id"]
    flight.post(f"/seat-holds/{hold_id}/confirm")

    again = flight.post(f"/seat-holds/{hold_id}/confirm")

    assert again.status_code == 200
    assert again.json()["status"] == "CONFIRMED"
    assert seats(flight) == (20, 10, 0, 10)  # not sold twice


def test_confirm_of_a_released_hold_is_409(flight):
    hold_id = hold_seats(flight, 3).json()["id"]
    flight.post(f"/seat-holds/{hold_id}/release")

    response = flight.post(f"/seat-holds/{hold_id}/confirm")

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "conflict"
    assert set(error) == ERROR_KEYS
    assert seats(flight) == (20, 7, 0, 13)


def test_release_frees_the_seats(flight):
    hold_id = hold_seats(flight, 3).json()["id"]

    response = flight.post(f"/seat-holds/{hold_id}/release")

    assert response.status_code == 200
    assert response.json()["status"] == "RELEASED"
    assert seats(flight) == (20, 7, 0, 13)


def test_release_twice_is_safe(flight):
    hold_id = hold_seats(flight, 3).json()["id"]
    flight.post(f"/seat-holds/{hold_id}/release")

    again = flight.post(f"/seat-holds/{hold_id}/release")

    assert again.status_code == 200
    assert again.json()["status"] == "RELEASED"
    assert seats(flight) == (20, 7, 0, 13)  # not freed twice


def test_release_of_a_confirmed_hold_is_409(flight):
    hold_id = hold_seats(flight, 3).json()["id"]
    flight.post(f"/seat-holds/{hold_id}/confirm")

    response = flight.post(f"/seat-holds/{hold_id}/release")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"
    assert seats(flight) == (20, 10, 0, 10)


def test_same_key_after_a_release_returns_the_released_hold(flight):
    first = hold_seats(flight, 3).json()
    flight.post(f"/seat-holds/{first['id']}/release")

    again = hold_seats(flight, 3)

    assert again.status_code == 200
    assert again.json()["id"] == first["id"]
    assert again.json()["status"] == "RELEASED"
    assert seats(flight) == (20, 7, 0, 13)  # the seats are not held again


def test_released_seats_can_be_held_by_another_case(flight):
    first = hold_seats(flight, 13).json()
    assert hold_seats(flight, 1, case_id="case-2").status_code == 409
    flight.post(f"/seat-holds/{first['id']}/release")

    assert hold_seats(flight, 1, case_id="case-2").status_code == 201


@pytest.mark.parametrize("action", ["confirm", "release"])
def test_unknown_hold_is_404(client, action):
    response = client.post(f"/seat-holds/999/{action}")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


@pytest.mark.parametrize("action", ["confirm", "release"])
def test_hold_id_must_be_a_number(client, action):
    assert client.post(f"/seat-holds/abc/{action}").status_code == 422
