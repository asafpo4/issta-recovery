"""POST /airline/delays: the airline reports a new departure time with a TIM webhook. No seat changes."""

from test_airline import NOTICE_1, FakeTrips, clock, trips  # noqa: F401  (fixtures)
from helpers import FLIGHT_TIME, block, get_block

DELAY = {
    "flight_number": "6H123",
    "direction": "D",
    "scheduled_time": FLIGHT_TIME,
    "new_time": "2026-12-08T14:30:00Z",
}


def test_it_sends_tim_with_utc_times_and_changes_no_seats(client, db, trips, clock):  # noqa: F811
    client.put("/seat-blocks", json={"blocks": [block()]})
    before = get_block(client).json()

    response = client.post("/airline/delays", json=DELAY | {"new_time": "2026-12-08T16:30:00+02:00"})

    assert response.status_code == 200
    assert response.json()["trips_answer"] == "accepted"
    assert trips.sent_bodies() == [
        {
            "type": "TIM",
            "flight_number": "6H123",
            "direction": "D",
            "scheduled_time": FLIGHT_TIME,
            "notice_at": "2026-12-02T10:15:00Z",
            "new_time": "2026-12-08T14:30:00Z",
        }
    ]
    assert trips.requests[0].headers["X-Webhook-Key"]
    assert get_block(client).json() == before


def test_trips_down_is_a_502(client, db, trips, clock):  # noqa: F811
    trips.down = True

    assert client.post("/airline/delays", json=DELAY).status_code == 502


def test_a_time_without_a_zone_is_refused(client, db, trips, clock):  # noqa: F811
    response = client.post("/airline/delays", json=DELAY | {"new_time": "2026-12-08T14:30:00"})

    assert response.status_code == 422
    assert trips.requests == []
