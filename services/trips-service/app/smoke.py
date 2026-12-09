"""The data of the deploy smoke test (step 18.6). Run on the instance by deploy/smoke_test.sh:

    python -m app.smoke create    one SMK flight, one booking, one segment. Prints: number direction time
    python -m app.smoke status    prints: case=<status|none> email=<status|none>
    python -m app.smoke cleanup   removes the smoke data and everything made from it. Prints: removed <n>

The flight number starts with SMK. agent-service sees that and uses no model, no seat search and no law search
for the job (app/handler.py there). The traveler address ends with .invalid, so the email is SKIPPED, never sent.
Nothing is printed except the flight, two status words and a count: no address, no key, no id.
"""

import sys
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone

import psycopg

from app.db import connect

# The same text as SMOKE_PREFIX in agent-service/app/handler.py. A test compares the two files.
SMOKE_PREFIX = "SMK"
SMOKE_FLIGHT_NUMBER = "SMK001"
SMOKE_EMAIL = "smoke@example.invalid"  # .invalid is reserved: no real mailbox, and never SES_VERIFIED_TO
DAYS_AHEAD = 300  # far away: no real flight is near it, so nothing real can be a candidate for it
AIRPORT = "ATH"  # a code of the distance table of agent-service
USAGE = "usage: python -m app.smoke create|status|cleanup"


class SmokeError(Exception):
    pass


@dataclass(frozen=True)
class SmokeFlight:
    flight_number: str
    direction: str
    scheduled_time: datetime


def create(conn: psycopg.Connection, now: datetime) -> SmokeFlight:
    """Insert the flight, one booking and its segment, in one transaction. Refuses when the flight exists."""
    flight_time = datetime.combine((now + timedelta(days=DAYS_AHEAD)).date(), time(12, 0), tzinfo=timezone.utc)
    try:
        if conn.execute("SELECT 1 FROM flight WHERE flight_number = %s", (SMOKE_FLIGHT_NUMBER,)).fetchone():
            raise SmokeError("the smoke flight already exists: run cleanup first")
        flight_id = conn.execute(
            "INSERT INTO flight (flight_number, direction, airport_code, scheduled_time) "
            "VALUES (%s, 'D', %s, %s) RETURNING id",
            (SMOKE_FLIGHT_NUMBER, AIRPORT, flight_time),
        ).fetchone()[0]
        booking_id = conn.execute(
            "INSERT INTO booking (traveler_name, traveler_email, passenger_count, package_price) "
            "VALUES ('Smoke Test', %s, 1, 100) RETURNING id",
            (SMOKE_EMAIL,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO segment (booking_id, flight_id, leg) VALUES (%s, %s, 'outbound')", (booking_id, flight_id)
        )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return SmokeFlight(SMOKE_FLIGHT_NUMBER, "D", flight_time)


# Smoke bookings: those with a segment on the smoke flights and on no other flight. A booking that also flies on
# a real flight is real data and is never deleted.
SMOKE_BOOKINGS = """
    SELECT DISTINCT s.booking_id FROM segment s
    WHERE s.flight_id = ANY(%(flights)s)
      AND NOT EXISTS (SELECT 1 FROM segment o WHERE o.booking_id = s.booking_id AND o.flight_id <> ALL(%(flights)s))
"""
SMOKE_CASES = """
    SELECT id FROM case_
    WHERE booking_id = ANY(%(bookings)s)
       OR disruption_id IN (SELECT id FROM disruption WHERE flight_id = ANY(%(flights)s))
"""


def cleanup(conn: psycopg.Connection, flight_number: str = SMOKE_FLIGHT_NUMBER) -> int:
    """Delete the smoke flight and every row made from it. Returns the number of flights removed (0: none there).

    Refuses a flight number that does not start with SMK. All in one transaction: when any row is still used by
    data that is not smoke data, nothing is deleted and SmokeError says so.

    The order follows the foreign keys, children before parents:
      1. case_.chosen_offer_id is set to NULL (case_ and offer point at each other)
      2. email_delivery, then notification   (notification -> case_)
      3. offer                               (offer -> case_)
      4. case_                               (case_ -> booking, disruption)
      5. hotel_stay, then segment            (-> booking, flight)
      6. disruption                          (-> flight)
      7. booking
      8. flight                              (last: segment, disruption and offer.flight_id pointed at it)
    """
    if not flight_number.startswith(SMOKE_PREFIX):
        raise SmokeError("not a smoke flight: refused")
    try:
        flights = [row[0] for row in conn.execute("SELECT id FROM flight WHERE flight_number = %s", (flight_number,))]
        if not flights:
            conn.rollback()
            return 0
        bookings = [row[0] for row in conn.execute(SMOKE_BOOKINGS, {"flights": flights})]
        cases = [row[0] for row in conn.execute(SMOKE_CASES, {"bookings": bookings, "flights": flights})]
        conn.execute("UPDATE case_ SET chosen_offer_id = NULL WHERE id = ANY(%s)", (cases,))
        conn.execute(
            "DELETE FROM email_delivery WHERE notification_id IN (SELECT id FROM notification WHERE case_id = ANY(%s))",
            (cases,),
        )
        conn.execute("DELETE FROM notification WHERE case_id = ANY(%s)", (cases,))
        conn.execute("DELETE FROM offer WHERE case_id = ANY(%s)", (cases,))
        conn.execute("DELETE FROM case_ WHERE id = ANY(%s)", (cases,))
        conn.execute("DELETE FROM hotel_stay WHERE booking_id = ANY(%s)", (bookings,))
        conn.execute("DELETE FROM segment WHERE booking_id = ANY(%s)", (bookings,))
        conn.execute("DELETE FROM disruption WHERE flight_id = ANY(%s)", (flights,))
        conn.execute("DELETE FROM booking WHERE id = ANY(%s)", (bookings,))
        conn.execute("DELETE FROM flight WHERE id = ANY(%s)", (flights,))
        conn.commit()
    except psycopg.errors.ForeignKeyViolation:
        conn.rollback()
        raise SmokeError("the smoke flight is still used by data that is not smoke data: nothing deleted") from None
    except BaseException:
        conn.rollback()
        raise
    return len(flights)


STATUS = """
    SELECT c.status, e.status FROM case_ c
    JOIN disruption d ON d.id = c.disruption_id
    JOIN flight f ON f.id = d.flight_id
    LEFT JOIN notification n ON n.case_id = c.id
    LEFT JOIN email_delivery e ON e.notification_id = n.id
    WHERE f.flight_number = %s
    ORDER BY c.id DESC, n.id DESC
    LIMIT 1
"""


def status(conn: psycopg.Connection, flight_number: str = SMOKE_FLIGHT_NUMBER) -> str:
    """The case of the smoke flight and the email status of its notification. 'none' = not there yet."""
    row = conn.execute(STATUS, (flight_number,)).fetchone()
    conn.rollback()  # read only: end the transaction, so the next call sees new rows
    case_status, email_status = row if row else (None, None)
    return f"case={case_status or 'none'} email={email_status or 'none'}"


def run(command: str, conn: psycopg.Connection, now: datetime) -> str:
    """One command, and the one line it prints."""
    if command == "create":
        made = create(conn, now)
        return f"{made.flight_number} {made.direction} {made.scheduled_time:%Y-%m-%dT%H:%M:%SZ}"
    if command == "status":
        return status(conn)
    if command == "cleanup":
        return f"removed {cleanup(conn)}"
    raise SmokeError(USAGE)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        if len(args) != 1:
            raise SmokeError(USAGE)
        with connect() as conn:
            print(run(args[0], conn, datetime.now(timezone.utc)))
    except SmokeError as exc:
        print(f"smoke: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # the text of a database error can hold the address of the database
        print(f"smoke: {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
