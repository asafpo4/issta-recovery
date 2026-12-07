"""The demo scenario: one flight to cancel, a better flight with 2 seats, and two bookings with different policies."""

import json
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx2
import pytest

from app.config import SERVICE_DIR
from app.scenario import AIRPORT, ScenarioError, build_scenario
from app.weekly import ISRAEL, load_weekly_table

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=ISRAEL)
TABLE = load_weekly_table(SERVICE_DIR / "fixtures" / "flights.json")
URL = "http://127.0.0.1:8001"


class Supplier:
    def __init__(self, status=200):
        self.requests = []
        self.status = status
        self.client = httpx2.Client(base_url=URL, transport=httpx2.MockTransport(self.handle))

    def handle(self, request):
        self.requests.append(request)
        return httpx2.Response(self.status, json={"received": 1})


def build(db, supplier, now=NOW, **kwargs):
    return build_scenario(db, now, URL, supplier.client, **kwargs)


def query(db, sql):
    rows = db.execute(sql).fetchall()
    db.rollback()
    return rows


def test_the_scenario_has_two_bookings_with_different_policies(db):
    result = build(db, Supplier())

    assert result.created is True
    assert result.booking_a < result.booking_b  # A has the lower id: today's order gives A the good flight
    assert query(db, "SELECT booking_id, check_in, check_out, nightly_price, free_cancel_until "
                     "FROM hotel_stay ORDER BY booking_id") == [
        (result.booking_a, date(2026, 12, 22), date(2026, 12, 27), Decimal("600"), date(2026, 12, 22)),
        (result.booking_b, date(2026, 12, 22), date(2026, 12, 27), Decimal("600"), date(2025, 12, 22)),
    ]
    assert query(db, "SELECT passenger_count FROM booking ORDER BY id") == [(2,), (2,)]


def test_the_seat_blocks_leave_two_seats_on_the_better_flight(db):
    supplier = Supplier()

    build(db, supplier)

    put, post = supplier.requests
    assert (put.method, put.url.path) == ("PUT", "/seat-blocks")
    free = {b["flight_number"]: b["total"] - b["sold"] for b in json.loads(put.content)["blocks"]}
    assert (free["9002"], free["9003"]) == (2, 10)
    assert (post.method, post.url.path) == ("POST", "/hotel-reservations")
    assert len(json.loads(post.content)["reservations"]) == 2


def test_running_it_again_adds_nothing_and_does_not_reset_seats(db):
    first = build(db, Supplier())
    supplier = Supplier()

    second = build(db, supplier)

    assert second.created is False
    assert (second.booking_a, second.booking_b) == (first.booking_a, first.booking_b)
    assert query(db, "SELECT count(*) FROM booking") == [(2,)]
    assert [r.url.path for r in supplier.requests] == ["/hotel-reservations"]  # add only, so safe


def test_a_supplier_error_stores_nothing(db):
    with pytest.raises(ScenarioError):
        build(db, Supplier(status=500))

    assert query(db, "SELECT count(*) FROM booking") == [(0,)]


def test_a_second_scenario_close_to_the_first_is_refused(db):
    build(db, Supplier())

    with pytest.raises(ScenarioError, match="--days"):
        build(db, Supplier(), now=NOW + timedelta(days=1))


def test_a_date_without_legal_amounts_is_refused(db):
    with pytest.raises(ScenarioError, match="2026"):
        build(db, Supplier(), days=40)


def test_the_weekly_table_never_departs_to_the_scenario_airport_in_any_week():
    # A real flight there would become a third replacement and change the expected result.
    for offset in range(7):
        day = NOW.date() + timedelta(days=offset)
        assert AIRPORT not in {f.airport_code for f in TABLE.flights_on(day, "D")}
