"""The scenario flight is 15 days ahead: with a normal seed it is past the 200 rows the demo lists."""

from datetime import datetime, timedelta

import httpx2

from app.demo import MAX_ROWS, change_flight, list_flights
from app.weekly import ISRAEL
from tests.helpers import add_flight_with_booking

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=ISRAEL)


def many_earlier_flights(db):
    for n in range(MAX_ROWS + 5):
        add_flight_with_booking(db, flight_number=str(1000 + n), scheduled_time=NOW + timedelta(hours=1, minutes=n))


def test_the_scenario_flight_is_listed_first_and_the_rest_stay_in_time_order(db):
    many_earlier_flights(db)
    add_flight_with_booking(db, flight_number="9001", scheduled_time=NOW + timedelta(days=15))

    numbers = [f["flight_number"] for f in list_flights(db, NOW)]
    db.rollback()

    assert numbers[:3] == ["9001", "1000", "1001"]
    assert len(numbers) == MAX_ROWS


def test_the_scenario_flight_can_be_cancelled(db):
    many_earlier_flights(db)
    flight_id = add_flight_with_booking(db, flight_number="9001", scheduled_time=NOW + timedelta(days=15))
    client = httpx2.Client(
        base_url="http://127.0.0.1:8001",
        transport=httpx2.MockTransport(lambda r: httpx2.Response(200, json={"trips_answer": "accepted"})),
    )

    assert change_flight(db, client, flight_id, NOW) is None  # None = sent; a Page = refused
