import pytest

import app.seats
from helpers import block, get_block, hold_seats

# The window used by most tests: 2026-12-08 08:00 to 2026-12-10 08:00, UTC.
FROM = "2026-12-08T08:00:00Z"
TO = "2026-12-10T08:00:00Z"


def put(client, *blocks):
    assert client.put("/seat-blocks", json={"blocks": list(blocks)}).status_code == 200


def search(client, airport="ATH", direction="D", from_=FROM, to=TO):
    return client.get(
        "/seat-blocks/search",
        params={"airport_code": airport, "direction": direction, "from": from_, "to": to},
    )


def numbers(response):
    return [item["flight_number"] for item in response.json()]


def test_returns_the_blocks_of_this_airport_and_direction_in_the_window(client):
    put(
        client,
        block("A1", "2026-12-08T12:00:00Z"),
        block("OTHER-AIRPORT", "2026-12-08T12:00:00Z", airport_code="BER"),
        block("OTHER-DIRECTION", "2026-12-08T12:00:00Z", direction="A"),
        block("TOO-EARLY", "2026-12-08T07:59:59Z"),
        block("TOO-LATE", "2026-12-10T08:00:01Z"),
    )

    response = search(client)

    assert response.status_code == 200
    assert numbers(response) == ["A1"]


def test_both_ends_of_the_window_are_inclusive(client):
    put(client, block("AT-FROM", FROM), block("AT-TO", TO))

    assert numbers(search(client)) == ["AT-FROM", "AT-TO"]


def test_order_is_time_then_flight_number(client):
    put(
        client,
        block("B2", "2026-12-09T10:00:00Z"),
        block("Z9", "2026-12-08T10:00:00Z"),
        block("A1", "2026-12-09T10:00:00Z"),
        block("M5", "2026-12-08T09:00:00Z"),
    )

    assert numbers(search(client)) == ["M5", "Z9", "A1", "B2"]


def test_nothing_in_the_window_is_an_empty_list(client):
    response = search(client)

    assert response.status_code == 200
    assert response.json() == []


def test_a_cancelled_block_is_returned_with_free_zero(client, db):
    put(client, block("CNL", "2026-12-08T12:00:00Z", total=20, sold=5))
    db.execute("UPDATE seat_block SET cancelled_at = now() WHERE flight_number = 'CNL'")
    db.commit()

    item = search(client).json()[0]

    assert item["cancelled"] is True
    assert item["free"] == 0


def test_held_seats_reduce_free(client):
    put(client, block("H1", "2026-12-08T12:00:00Z", total=20, sold=7))
    assert hold_seats(client, 5, number="H1", when="2026-12-08T12:00:00Z").status_code == 201

    item = search(client).json()[0]

    assert (item["sold"], item["held"], item["free"]) == (7, 5, 8)


def test_times_in_the_answer_are_utc_with_z(client):
    put(client, block("TZ", "2026-12-08T14:00:00+02:00"))

    assert search(client).json()[0]["scheduled_time"] == "2026-12-08T12:00:00Z"


def test_the_window_can_be_given_with_an_offset(client):
    put(client, block("OFF", "2026-12-08T08:00:00Z"))

    # 10:00+02:00 is the same instant as 08:00Z, and the window start is inclusive.
    assert numbers(search(client, from_="2026-12-08T10:00:00+02:00")) == ["OFF"]


def test_a_block_in_the_list_equals_the_same_block_from_the_single_get(client):
    put(client, block("SAME", "2026-12-08T12:00:00Z"))

    from_list = search(client).json()[0]
    single = get_block(client, "SAME", "D", "2026-12-08T12:00:00Z").json()

    assert from_list == single


def test_the_single_get_still_works(client):
    put(client, block())

    assert get_block(client).status_code == 200


def test_exactly_the_cap_is_ok_and_one_more_is_422(client, monkeypatch):
    monkeypatch.setattr(app.seats, "MAX_SEARCH_RESULTS", 2)
    put(client, block("C1", "2026-12-08T10:00:00Z"), block("C2", "2026-12-08T11:00:00Z"))

    assert search(client).status_code == 200

    put(client, block("C3", "2026-12-08T12:00:00Z"))
    too_many = search(client)

    assert too_many.status_code == 422
    assert too_many.json()["error"]["code"] == "validation_error"


def test_the_cap_is_100():
    assert app.seats.MAX_SEARCH_RESULTS == 100


@pytest.mark.parametrize(
    "params",
    [
        {"direction": "D", "from": FROM, "to": TO},  # no airport_code
        {"airport_code": "ATH", "from": FROM, "to": TO},  # no direction
        {"airport_code": "ATH", "direction": "D", "to": TO},  # no from
        {"airport_code": "ATH", "direction": "D", "from": FROM},  # no to
        {"airport_code": "", "direction": "D", "from": FROM, "to": TO},  # empty airport
        {"airport_code": "ATH", "direction": "X", "from": FROM, "to": TO},  # bad direction
        {"airport_code": "ATH", "direction": "D", "from": "2026-12-08T08:00:00", "to": TO},  # naive from
        {"airport_code": "ATH", "direction": "D", "from": FROM, "to": "2026-12-10T08:00:00"},  # naive to
        {"airport_code": "ATH", "direction": "D", "from": TO, "to": FROM},  # from after to
    ],
)
def test_bad_parameters_are_422(client, params):
    response = client.get("/seat-blocks/search", params=params)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_from_equal_to_is_allowed(client):
    put(client, block("ONE", FROM))

    assert numbers(search(client, from_=FROM, to=FROM)) == ["ONE"]
