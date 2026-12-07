"""The hotel stay of a booking: invented data, stored here, with its reservation at suppliers-sim."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx2
import psycopg

from app.weekly import ISRAEL

FLIGHT_DURATION = timedelta(hours=3)  # assumption: every flight takes 3 hours
NIGHT_ENDS = timedelta(hours=6)  # assumption: an arrival before 06:00 belongs to the night before
RATE_PER_PASSENGER = Decimal(300)  # NIS a night
PREMIUM_RATE_PER_PASSENGER = Decimal(1100)
# A non-refundable stay gets a free-cancel date this long before check-in: it has always passed.
LONG_PAST = timedelta(days=365)


class HotelError(Exception):
    """suppliers-sim did not take the reservations."""


@dataclass(frozen=True)
class HotelStay:
    check_in: date
    check_out: date
    nightly_price: Decimal  # the whole booking, not one passenger
    free_cancel_until: date

    @property
    def price_paid(self) -> Decimal:
        return self.nightly_price * (self.check_out - self.check_in).days


def stay_dates(outbound_time: datetime, return_time: datetime) -> tuple[date, date]:
    """Check-in and check-out. Both flight times are the Ben Gurion ones (departure, then arrival)."""
    check_in = (outbound_time + FLIGHT_DURATION - NIGHT_ENDS).astimezone(ISRAEL).date()
    check_out = (return_time - FLIGHT_DURATION).astimezone(ISRAEL).date()
    return check_in, max(check_out, check_in + timedelta(days=1))


def invented_stay(
    booking_id: int, passengers: int, outbound_time: datetime, return_time: datetime
) -> HotelStay | None:
    """Fixed by the booking id. Every 5th booking is flight only (None). Ids ending in 1 are premium.
    Of the others, every 3rd has free cancellation."""
    if booking_id % 5 == 0:
        return None
    check_in, check_out = stay_dates(outbound_time, return_time)
    premium = booking_id % 10 == 1
    free = not premium and booking_id % 3 == 0
    rate = PREMIUM_RATE_PER_PASSENGER if premium else RATE_PER_PASSENGER
    return HotelStay(
        check_in=check_in,
        check_out=check_out,
        nightly_price=rate * passengers,
        free_cancel_until=check_in if free else check_in - LONG_PAST,
    )


def save_stay(conn: psycopg.Connection, booking_id: int, stay: HotelStay) -> None:
    conn.execute(
        """
        INSERT INTO hotel_stay
            (booking_id, check_in, check_out, nightly_price, price_paid, free_cancel_until)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (booking_id) DO NOTHING
        """,
        (booking_id, stay.check_in, stay.check_out, stay.nightly_price, stay.price_paid,
         stay.free_cancel_until),
    )


def ensure_hotel_stays(conn: psycopg.Connection) -> int:
    """Give a stay to every ACTIVE booking that should have one, also bookings made before hotels existed.
    Returns how many were added."""
    with conn.transaction():
        rows = conn.execute(
            """
            SELECT b.id, b.passenger_count, fo.scheduled_time, fr.scheduled_time
            FROM booking b
            JOIN segment o ON o.booking_id = b.id AND o.leg = 'outbound'
            JOIN flight fo ON fo.id = o.flight_id
            JOIN segment r ON r.booking_id = b.id AND r.leg = 'return'
            JOIN flight fr ON fr.id = r.flight_id
            WHERE b.status = 'ACTIVE' AND NOT EXISTS (SELECT 1 FROM hotel_stay h WHERE h.booking_id = b.id)
            ORDER BY b.id
            """
        ).fetchall()
        added = 0
        for booking_id, passengers, outbound_time, return_time in rows:
            stay = invented_stay(booking_id, passengers, outbound_time, return_time)
            if stay is not None:
                save_stay(conn, booking_id, stay)
                added += 1
    return added


def send_reservations(conn: psycopg.Connection, supplier_url: str, client: httpx2.Client) -> int:
    """Send every stay of an ACTIVE booking. suppliers-sim only adds the missing ones, so this is safe to repeat."""
    with conn.transaction():
        rows = conn.execute(
            """
            SELECT h.booking_id, h.check_in, h.check_out
            FROM hotel_stay h JOIN booking b ON b.id = h.booking_id
            WHERE b.status = 'ACTIVE' ORDER BY h.booking_id
            """
        ).fetchall()
    if not rows:
        return 0
    body = {
        "reservations": [
            {"booking_id": booking_id, "check_in": check_in.isoformat(), "check_out": check_out.isoformat()}
            for booking_id, check_in, check_out in rows
        ]
    }
    try:
        response = client.post(f"{supplier_url.rstrip('/')}/hotel-reservations", json=body)
    except httpx2.HTTPError as exc:
        raise HotelError(f"suppliers-sim is unreachable ({type(exc).__name__})") from None
    if response.status_code != 200:
        raise HotelError(f"suppliers-sim answered {response.status_code}")
    return len(rows)
