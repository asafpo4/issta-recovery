"""The demo scenario for hotel priority: a flight to cancel, a better replacement with only 2 seats, and two
bookings of 2 passengers. Booking A has free cancellation, booking B does not.

    uv run python -m app.scenario [--days 15]

The flights are invented (9001 to 9004), to Warsaw: the weekly table has no departure there, so the only
replacements are 9002 (same day) and 9003 (next day).
"""

import argparse
from dataclasses import dataclass
from datetime import datetime, time, timedelta

import httpx2
import psycopg

from app.config import get_settings
from app.db import connect, init_schema
from app.hotel import (
    LONG_PAST,
    RATE_PER_PASSENGER,
    HotelError,
    HotelStay,
    save_stay,
    send_reservations,
    stay_dates,
)
from app.weekly import ISRAEL

DAYS_AHEAD = 15  # 14 days or more of notice: no compensation, so only the hotel differs
AIRPORT = "WAW"
CANDIDATE_WINDOW = timedelta(hours=48)  # the same window agent-service searches
AMOUNTS_YEAR = 2026  # agent-service has legal amounts for this year only (spec assumption 9)
PASSENGERS = 2


class ScenarioError(Exception):
    pass


@dataclass(frozen=True)
class ScenarioResult:
    cancel_time: datetime  # of flight 9001
    booking_a: int  # free cancellation
    booking_b: int  # non-refundable
    created: bool


def _flights(day) -> dict[str, tuple[str, datetime, int]]:
    """number -> (direction, time, seats already sold out of 20)."""

    def at(offset: int, hour: int) -> datetime:
        return datetime.combine(day + timedelta(days=offset), time(hour), tzinfo=ISRAEL)

    return {
        "9001": ("D", at(0, 9), 4),
        "9002": ("D", at(0, 14), 18),  # 2 free seats
        "9003": ("D", at(1, 9), 10),
        "9004": ("A", at(5, 18), 4),  # the return flight of both bookings
    }


def _put_blocks(flights, supplier_url: str, client: httpx2.Client) -> None:
    blocks = [
        {"flight_number": number, "direction": direction, "airport_code": AIRPORT,
         "scheduled_time": when.isoformat(), "total": 20, "sold": sold}
        for number, (direction, when, sold) in flights.items()
    ]
    try:
        response = client.put(f"{supplier_url.rstrip('/')}/seat-blocks", json={"blocks": blocks})
    except httpx2.HTTPError as exc:
        raise ScenarioError(f"suppliers-sim is unreachable ({type(exc).__name__})") from None
    if response.status_code != 200:
        raise ScenarioError(f"suppliers-sim answered {response.status_code}")


def _existing(conn: psycopg.Connection, cancel_time: datetime) -> list[int]:
    """The bookings of a scenario on exactly this date. Refuses one that is close enough to mix with it."""
    with conn.transaction():
        rows = conn.execute(
            """
            SELECT f.scheduled_time, s.booking_id FROM flight f JOIN segment s ON s.flight_id = f.id
            WHERE f.flight_number = '9001' AND f.scheduled_time BETWEEN %s AND %s
            ORDER BY s.booking_id
            """,
            (cancel_time - 2 * CANDIDATE_WINDOW, cancel_time + 2 * CANDIDATE_WINDOW),
        ).fetchall()
    if any(when != cancel_time for when, _ in rows):
        raise ScenarioError("an earlier scenario is too close to this date: use another --days, 5 or more apart")
    return [booking_id for _, booking_id in rows]


def _write(conn: psycopg.Connection, flights) -> list[int]:
    check_in, check_out = stay_dates(flights["9001"][1], flights["9004"][1])
    with conn.transaction():
        ids = {}
        for number, (direction, when, _) in flights.items():
            ids[number] = conn.execute(
                """
                INSERT INTO flight (flight_number, direction, airport_code, scheduled_time) VALUES (%s, %s, %s, %s)
                ON CONFLICT (flight_number, direction, scheduled_time) DO UPDATE SET airport_code = EXCLUDED.airport_code
                RETURNING id
                """,
                (number, direction, AIRPORT, when),
            ).fetchone()[0]
        bookings = []
        # A first, so it has the lower booking and case number.
        for name, free_until in (("Scenario A", check_in), ("Scenario B", check_in - LONG_PAST)):
            booking_id = conn.execute(
                "INSERT INTO booking (traveler_name, traveler_email, passenger_count, package_price) "
                "VALUES (%s, %s, %s, %s) RETURNING id",
                (name, f"{name.replace(' ', '.').lower()}@example.com", PASSENGERS, 5400),
            ).fetchone()[0]
            for leg, number in (("outbound", "9001"), ("return", "9004")):
                conn.execute(
                    "INSERT INTO segment (booking_id, flight_id, leg) VALUES (%s, %s, %s)",
                    (booking_id, ids[number], leg),
                )
            stay = HotelStay(check_in, check_out, RATE_PER_PASSENGER * PASSENGERS, free_until)
            save_stay(conn, booking_id, stay)
            bookings.append(booking_id)
    return bookings


def build_scenario(
    conn: psycopg.Connection,
    now: datetime,
    supplier_url: str,
    client: httpx2.Client,
    days: int = DAYS_AHEAD,
) -> ScenarioResult:
    day = now.astimezone(ISRAEL).date() + timedelta(days=days)
    flights = _flights(day)
    if flights["9001"][1].year != AMOUNTS_YEAR:
        raise ScenarioError(f"legal amounts exist only for {AMOUNTS_YEAR}: use a smaller --days")
    cancel_time = flights["9001"][1]
    bookings = _existing(conn, cancel_time)
    created = not bookings
    if created:
        # Seats first: if suppliers-sim is down, nothing is stored. On a repeat they are not sent again,
        # because that would reset the seats sold since.
        _put_blocks(flights, supplier_url, client)
        bookings = _write(conn, flights)
    try:
        send_reservations(conn, supplier_url, client)
    except HotelError as exc:
        raise ScenarioError(f"{exc}. Run the command again.") from None
    return ScenarioResult(cancel_time, bookings[0], bookings[1], created)


def main() -> None:
    parser = argparse.ArgumentParser(description="Create the hotel priority demo scenario.")
    parser.add_argument("--days", type=int, default=DAYS_AHEAD)
    args = parser.parse_args()
    settings = get_settings()
    try:
        with connect() as conn, httpx2.Client(timeout=30) as client:
            init_schema(conn)
            result = build_scenario(conn, datetime.now(ISRAEL), settings.suppliers_url, client, args.days)
    except ScenarioError as exc:
        raise SystemExit(f"Scenario stopped: {exc}")
    print(
        f"{'Created' if result.created else 'Already there'}: cancel flight 9001 to {AIRPORT}, "
        f"{result.cancel_time:%d-%m-%Y %H:%M}.\n"
        f"Booking {result.booking_a}: free cancellation. Booking {result.booking_b}: non-refundable.\n"
        f"Reservations: {settings.suppliers_url.rstrip('/')}/hotel-reservations"
        f"?booking_id={result.booking_a}&booking_id={result.booking_b}"
    )


if __name__ == "__main__":
    main()
