"""Shared helpers for the database tests of trips-service."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

import psycopg
from psycopg import sql


@contextmanager
def new_connection(database_url: str, schema: str) -> Iterator[psycopg.Connection]:
    # A separate connection on the test schema. It only closes at the end: it never commits
    # for the caller, so a test sees only what the code under test really committed.
    conn = psycopg.connect(database_url)
    try:
        conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
        conn.commit()
        yield conn
    finally:
        conn.close()


def add_flight_with_booking(
    conn: psycopg.Connection,
    *,
    flight_number: str = "6H123",
    direction: str = "D",
    scheduled_time: datetime,
    booking_status: str = "ACTIVE",
    leg: str = "outbound",
) -> int:
    """One flight with one booking on it. Returns the flight id. Commits, so other connections see it."""
    flight_id = conn.execute(
        """
        INSERT INTO flight (flight_number, direction, airport_code, scheduled_time)
        VALUES (%s, %s, 'TLV', %s) RETURNING id
        """,
        (flight_number, direction, scheduled_time),
    ).fetchone()[0]
    booking_id = conn.execute(
        """
        INSERT INTO booking (traveler_name, traveler_email, passenger_count, package_price, status)
        VALUES ('Test Traveler', 'traveler@example.com', 2, 500, %s) RETURNING id
        """,
        (booking_status,),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO segment (booking_id, flight_id, leg) VALUES (%s, %s, %s)",
        (booking_id, flight_id, leg),
    )
    conn.commit()
    return flight_id


def add_booking_on_flight(
    conn: psycopg.Connection,
    *,
    flight_id: int,
    leg: str = "outbound",
    booking_status: str = "ACTIVE",
) -> int:
    """One more booking with one segment on a flight that already exists. Returns the booking id. Commits."""
    booking_id = conn.execute(
        """
        INSERT INTO booking (traveler_name, traveler_email, passenger_count, package_price, status)
        VALUES ('Test Traveler', 'traveler@example.com', 2, 500, %s) RETURNING id
        """,
        (booking_status,),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO segment (booking_id, flight_id, leg) VALUES (%s, %s, %s)",
        (booking_id, flight_id, leg),
    )
    conn.commit()
    return booking_id


def add_segment(conn: psycopg.Connection, *, booking_id: int, flight_id: int, leg: str) -> None:
    """One more leg for an existing booking (for example its return flight). Commits."""
    conn.execute(
        "INSERT INTO segment (booking_id, flight_id, leg) VALUES (%s, %s, %s)",
        (booking_id, flight_id, leg),
    )
    conn.commit()


def add_flight_without_booking(
    conn: psycopg.Connection,
    *,
    flight_number: str = "6H123",
    direction: str = "D",
    scheduled_time: datetime,
) -> None:
    conn.execute(
        "INSERT INTO flight (flight_number, direction, airport_code, scheduled_time) VALUES (%s, %s, 'TLV', %s)",
        (flight_number, direction, scheduled_time),
    )
    conn.commit()


def count_rows(conn: psycopg.Connection, table: str) -> int:
    return conn.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))).fetchone()[0]


def add_case(conn: psycopg.Connection, *, status: str = "OPEN", flight_number: str = "6H123") -> int:
    """One flight with a booking, a disruption and one case with the given status. Returns the case id. Commits."""
    flight_id = add_flight_with_booking(
        conn, flight_number=flight_number, scheduled_time=datetime(2026, 12, 8, 13, 30, tzinfo=timezone.utc)
    )
    booking_id = conn.execute("SELECT booking_id FROM segment WHERE flight_id = %s", (flight_id,)).fetchone()[0]
    disruption_id = conn.execute(
        """
        INSERT INTO disruption (flight_id, type, source, notice_at)
        VALUES (%s, 'CANCELLED', 'AIRLINE_WEBHOOK', %s) RETURNING id
        """,
        (flight_id, datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)),
    ).fetchone()[0]
    case_id = conn.execute(
        "INSERT INTO case_ (booking_id, disruption_id, status) VALUES (%s, %s, %s) RETURNING id",
        (booking_id, disruption_id, status),
    ).fetchone()[0]
    conn.commit()
    return case_id
