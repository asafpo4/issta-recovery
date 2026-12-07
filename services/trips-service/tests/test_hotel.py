"""Invented hotel stays, their reservations at suppliers-sim, and how the demo page shows them."""

import json
from datetime import date, datetime
from decimal import Decimal

import httpx2
import pytest
from fastapi.testclient import TestClient

from app.demo import get_demo_client
from app.hotel import HotelError, ensure_hotel_stays, invented_stay, send_reservations
from app.internal import get_now
from app.main import app
from app.webhooks import get_db
from app.weekly import ISRAEL
from tests.helpers import add_booking_on_flight, add_case, add_flight_with_booking, add_segment, new_connection


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=ISRAEL)


# (departure from Ben Gurion, arrival at Ben Gurion) -> (check in, check out). Flights take 3 hours.
@pytest.mark.parametrize(
    "outbound, back, check_in, check_out",
    [
        (at(10, 9), at(15, 18), 10, 15),
        (at(10, 23), at(15, 18), 10, 15),  # lands 02:00 on the 11th: still the night of the 10th
        (at(10, 3), at(15, 18), 10, 15),  # lands 06:00: the night of the 10th starts here
        (at(10, 2), at(15, 18), 9, 15),  # lands 05:00: the night of the 9th
        (at(10, 9), at(16, 2), 10, 15),  # leaves abroad 23:00 on the 15th
    ],
)
def test_stay_dates(outbound, back, check_in, check_out):
    stay = invented_stay(1, 2, outbound, back)

    assert (stay.check_in, stay.check_out) == (date(2026, 12, check_in), date(2026, 12, check_out))


@pytest.mark.parametrize(
    "booking_id, nightly, free",
    [
        (2, "600", False),
        (3, "600", True),
        (11, "2200", False),  # premium: ids ending in 1
        (21, "2200", False),  # premium wins over "every 3rd is free"
    ],
)
def test_stay_price_and_policy(booking_id, nightly, free):
    stay = invented_stay(booking_id, 2, at(20, 9), at(25, 18))

    assert stay.nightly_price == Decimal(nightly)
    assert stay.price_paid == Decimal(nightly) * 5
    # Free: until the check-in day. Non-refundable: a day long past, at any notice time.
    assert stay.free_cancel_until == (date(2026, 12, 20) if free else date(2025, 12, 20))


@pytest.mark.parametrize("booking_id", [5, 10, 15, 30])
def test_every_5th_booking_is_flight_only(booking_id):
    assert invented_stay(booking_id, 2, at(20, 9), at(25, 18)) is None


def booked(db, **kwargs) -> int:
    """One ACTIVE booking with both legs. Returns the booking id."""
    out = add_flight_with_booking(db, scheduled_time=at(20, 9), **kwargs)
    back = add_flight_with_booking(db, flight_number="6H124", direction="A", scheduled_time=at(25, 18),
                                   booking_status="REFUNDED", leg="return")
    booking_id = db.execute("SELECT booking_id FROM segment WHERE flight_id = %s", (out,)).fetchone()[0]
    add_segment(db, booking_id=booking_id, flight_id=back, leg="return")
    return booking_id


def test_a_flight_only_booking_gets_no_stay_and_no_reservation(db):
    db.execute("SELECT setval(pg_get_serial_sequence('booking', 'id'), 5, false)")
    booked(db)  # booking 5
    db.execute("ALTER SEQUENCE booking_id_seq RESTART WITH 100")
    db.commit()
    supplier = Supplier()

    assert ensure_hotel_stays(db) == 0
    assert send_reservations(db, "http://127.0.0.1:8001", supplier.client) == 0
    assert stays(db) == [] and supplier.requests == []


def stays(db):
    rows = db.execute("SELECT booking_id, check_in, check_out FROM hotel_stay ORDER BY booking_id").fetchall()
    db.rollback()
    return rows


def test_only_active_bookings_with_both_legs_get_a_stay_once(db):
    booking_id = booked(db)  # it also makes a REFUNDED booking with one leg

    assert ensure_hotel_stays(db) == 1
    assert ensure_hotel_stays(db) == 0
    assert stays(db) == [(booking_id, date(2026, 12, 20), date(2026, 12, 25))]


class Supplier:
    def __init__(self, respond=None):
        self.requests = []
        self.respond = respond or (lambda request: httpx2.Response(200, json={"received": 1}))
        self.client = httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(self.handle))

    def handle(self, request):
        self.requests.append(request)
        return self.respond(request)


def test_reservations_are_sent_for_every_stay(db):
    booking_id = booked(db)
    ensure_hotel_stays(db)
    supplier = Supplier()

    assert send_reservations(db, "http://127.0.0.1:8001", supplier.client) == 1

    (request,) = supplier.requests
    assert (request.method, request.url.path) == ("POST", "/hotel-reservations")
    assert json.loads(request.content) == {
        "reservations": [{"booking_id": booking_id, "check_in": "2026-12-20", "check_out": "2026-12-25"}]
    }


def test_no_stay_means_no_call(db):
    supplier = Supplier()

    assert send_reservations(db, "http://127.0.0.1:8001", supplier.client) == 0
    assert supplier.requests == []


def test_a_supplier_error_is_raised(db):
    booked(db)
    ensure_hotel_stays(db)
    supplier = Supplier(lambda request: httpx2.Response(500))

    with pytest.raises(HotelError):
        send_reservations(db, "http://127.0.0.1:8001", supplier.client)


# ---------- the demo page ----------

RESERVATION = {
    "original_check_in": "2026-12-20", "original_check_out": "2026-12-25",
    "check_in": "2026-12-21", "check_out": "2026-12-25", "late_arrival": True, "status": "BOOKED",
}


@pytest.fixture
def page(db, database_url, test_schema):
    """GET /demo against a fake suppliers-sim chosen by the test."""

    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    def get(supplier: Supplier) -> str:
        app.dependency_overrides[get_db] = override
        app.dependency_overrides[get_now] = lambda: at(1, 9)
        app.dependency_overrides[get_demo_client] = lambda: supplier.client
        response = TestClient(app).get("/demo")
        assert response.status_code == 200
        return response.text

    yield get
    app.dependency_overrides.clear()


def case_with_stay(db) -> int:
    case_id = add_case(db)
    booking_id = db.execute("SELECT booking_id FROM case_ WHERE id = %s", (case_id,)).fetchone()[0]
    db.execute(
        "INSERT INTO hotel_stay (booking_id, check_in, check_out, nightly_price, price_paid, free_cancel_until) "
        "VALUES (%s, '2026-12-20', '2026-12-25', 600, 3000, '2025-12-20')",
        (booking_id,),
    )
    db.commit()
    return booking_id


def test_the_demo_shows_the_stay_and_the_reservation_before_and_now(db, page):
    booking_id = case_with_stay(db)
    supplier = Supplier(lambda r: httpx2.Response(200, json=[{"booking_id": booking_id, **RESERVATION}]))

    html = page(supplier)

    assert "20-12 to 25-12, 600.00 NIS a night, non-refundable" in html
    assert "Booked as 20-12 to 25-12" in html
    assert "Now BOOKED 21-12 to 25-12, late arrival" in html
    assert supplier.requests[0].url.params.get_list("booking_id") == [str(booking_id)]


@pytest.mark.parametrize("response", [httpx2.Response(500), httpx2.Response(200, text="no json")])
def test_the_demo_still_works_when_suppliers_sim_fails(db, page, response):
    case_with_stay(db)

    assert "Reservation not available" in page(Supplier(lambda r: response))


def test_the_demo_says_flight_only_and_asks_nothing(db, page):
    add_case(db)
    supplier = Supplier()

    assert "flight only" in page(supplier)
    assert supplier.requests == []
