"""Step 8h-delay: the private seat block of a delayed flight, and confirm on a cancelled flight."""

import pytest
from helpers import block, get_block, hold_seats

LATE = "2026-12-08T17:30:00Z"


def create(client, seats=5, when=LATE):
    body = {"flight_number": "6H123", "direction": "D", "airport_code": "ATH", "scheduled_time": when, "seats": seats}
    return client.post("/seat-blocks/delayed", json=body)


def seats_of(client, when=LATE):
    answer = get_block(client, when=when).json()
    return answer["total"], answer["sold"], answer["held"], answer["cancelled"]


def cancel(client, when=LATE):
    body = {"flight_number": "6H123", "direction": "D", "scheduled_time": when}
    assert client.post("/seat-blocks/cancel", json=body).status_code == 200


def test_a_delayed_block_has_exactly_the_asked_seats(client):
    assert create(client).json() == {"status": "created"}

    assert seats_of(client) == (5, 0, 0, False)


def test_a_repeat_never_resets_holds_or_sold_seats(client):
    create(client)
    first = hold_seats(client, 2, when=LATE).json()
    hold_seats(client, 3, case_id="case-2", when=LATE)
    client.post(f"/seat-holds/{first['id']}/confirm")

    assert create(client, seats=9).json() == {"status": "exists"}

    assert seats_of(client) == (5, 2, 3, False)


def test_a_repeat_does_not_revive_a_cancelled_block(client):
    create(client)
    cancel(client)

    create(client)

    assert seats_of(client)[3] is True


def test_the_search_does_not_show_a_delayed_block(client):
    client.put("/seat-blocks", json={"blocks": [block()]})
    create(client)

    params = {"direction": "D", "airport_code": "ATH", "from": "2026-12-08T00:00:00Z", "to": "2026-12-09T00:00:00Z"}
    found = client.get("/seat-blocks/search", params=params).json()

    assert [b["scheduled_time"] for b in found] == ["2026-12-08T08:30:00Z"]


def test_zero_seats_is_422(client):
    assert create(client, seats=0).status_code == 422


def test_confirm_of_a_held_seat_on_a_cancelled_flight_is_409_and_nothing_changes(client):
    create(client)
    hold = hold_seats(client, 2, when=LATE).json()
    cancel(client)

    response = client.post(f"/seat-holds/{hold['id']}/confirm")

    assert response.status_code == 409
    assert response.json()["error"]["message"] == "This flight is cancelled"
    assert seats_of(client) == (5, 0, 2, True)


def test_a_repeated_confirm_still_answers_200_after_the_cancellation(client):
    create(client)
    hold = hold_seats(client, 2, when=LATE).json()
    client.post(f"/seat-holds/{hold['id']}/confirm")
    cancel(client)

    response = client.post(f"/seat-holds/{hold['id']}/confirm")

    assert (response.status_code, response.json()["status"]) == (200, "CONFIRMED")


def test_a_hold_on_a_cancelled_flight_can_still_be_released(client):
    create(client)
    hold = hold_seats(client, 2, when=LATE).json()
    cancel(client)

    assert client.post(f"/seat-holds/{hold['id']}/release").status_code == 200
