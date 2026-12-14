"""Shared helpers for the database tests of trips-service."""

import json
import logging
import secrets
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import NamedTuple

import httpx2
import psycopg
import uvicorn
from psycopg import sql

from app.pages import LOGO_DATA_URI

# The one image of every page: the logo, an inline data: URI (base.html). Built from the same constant, so it
# matches the page exactly.
LOGO_TAG = f'<img class="logo" src="{LOGO_DATA_URI}" alt="Issta" width="200" height="50">'


def strip_logo(html: str) -> str:
    """The page text without the logo tag. Only that exact tag is removed: any other <img> still counts."""
    return html.replace(LOGO_TAG, "")


class _WithoutLogo:
    """A response with the same status and headers, and a text without the logo tag."""

    def __init__(self, response):
        self.status_code = response.status_code
        self.headers = response.headers
        self.text = strip_logo(response.text)


def without_logo(response):
    return _WithoutLogo(response)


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


class OfferedCase(NamedTuple):
    case_id: int
    token: str
    offer_ids: list[int]  # the alternatives in the order given, then the refund (if any)


def add_offered_case(
    conn: psycopg.Connection,
    *,
    status: str = "OFFERED",
    token: str | None = None,
    token_expires_at: datetime = datetime(2099, 1, 1, tzinfo=timezone.utc),
    booking_status: str = "ACTIVE",
    alternatives: tuple[dict, ...] = (),
    refund: tuple[str, str] | None = None,  # (refund_amount, compensation_amount) as text
    chosen: int | None = None,  # index into offer_ids
    cancelled_flight_number: str = "6H123",  # use another one to have two cases in one test
    cancelled_leg: bool = True,  # like step 3.4: the segment of the disrupted flight is already 'cancelled'
) -> OfferedCase:
    """A case with a token and stored offers, like the result of store_offers. Commits.

    Each alternative is a dict: flight_number, scheduled_time, expires_at, compensation (text);
    airport_code and direction are optional.
    """
    case_id = add_case(conn, status=status, flight_number=cancelled_flight_number)
    token = token or secrets.token_urlsafe(32)
    conn.execute(
        "UPDATE case_ SET token = %s, token_expires_at = %s WHERE id = %s", (token, token_expires_at, case_id)
    )
    conn.execute(
        "UPDATE booking SET status = %s WHERE id = (SELECT booking_id FROM case_ WHERE id = %s)",
        (booking_status, case_id),
    )
    if cancelled_leg:
        conn.execute(
            "UPDATE segment SET status = 'cancelled' WHERE booking_id = (SELECT booking_id FROM case_ WHERE id = %s)",
            (case_id,),
        )
    offer_ids = []
    for alt in alternatives:
        flight_id = conn.execute(
            "INSERT INTO flight (flight_number, direction, airport_code, scheduled_time) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            (alt["flight_number"], alt.get("direction", "D"), alt.get("airport_code", "ATH"), alt["scheduled_time"]),
        ).fetchone()[0]
        offer_ids.append(
            conn.execute(
                "INSERT INTO offer (case_id, kind, flight_id, hold_id, compensation_amount, expires_at) "
                "VALUES (%s, 'ALTERNATIVE', %s, %s, %s, %s) RETURNING id",
                (case_id, flight_id, alt.get("hold_id", "7"), alt["compensation"], alt["expires_at"]),
            ).fetchone()[0]
        )
    if refund:
        offer_ids.append(
            conn.execute(
                "INSERT INTO offer (case_id, kind, refund_amount, compensation_amount, expires_at) "
                "VALUES (%s, 'REFUND', %s, %s, %s) RETURNING id",
                (case_id, refund[0], refund[1], token_expires_at),
            ).fetchone()[0]
        )
    if chosen is not None:
        conn.execute(
            "UPDATE case_ SET chosen_offer_id = %s, chosen_at = %s WHERE id = %s",
            (offer_ids[chosen], datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc), case_id),
        )
    conn.commit()
    return OfferedCase(case_id, token, offer_ids)


@contextmanager
def running_server(app) -> Iterator[tuple[int, list[str]]]:
    """A real uvicorn server on a free port, in a thread. Yields (port, the access log lines).

    lifespan is off: the real startup would open the real trips schema. The caller sets the dependency overrides.
    """
    lines: list[str] = []

    class Collect(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_level="info"))
    access = logging.getLogger("uvicorn.access")
    handler = Collect()
    access.addHandler(handler)  # after Config(): uvicorn sets up its logging there
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.time() + 10
        while not server.started and time.time() < deadline:
            time.sleep(0.05)
        assert server.started
        yield server.servers[0].sockets[0].getsockname()[1], lines
    finally:
        server.should_exit = True
        thread.join(10)
        access.removeHandler(handler)


def agent_down_client() -> httpx2.Client:
    """A client of an agent that refuses the connection: the default of every test."""

    def refuse(request):
        raise httpx2.ConnectError("refused")

    return httpx2.Client(base_url="http://127.0.0.1:9", transport=httpx2.MockTransport(refuse))


class FakeAgent:
    """A fake agent-service. It records every request and answers with `respond` (default: 200 done)."""

    def __init__(self, respond=None):
        self.requests: list[httpx2.Request] = []
        self.respond = respond or (lambda request: httpx2.Response(200, json={"status": "done"}))
        self.client = httpx2.Client(base_url="http://127.0.0.1:9", transport=httpx2.MockTransport(self.handle))

    def handle(self, request):
        self.requests.append(request)
        return self.respond(request)

    def body(self, index: int = 0) -> dict:
        return json.loads(self.requests[index].content)


def add_return_leg(conn: psycopg.Connection, case_id: int, *, status: str = "confirmed") -> int:
    """A return segment (flight 6H999, direction A) for the booking of this case. Returns the segment's flight id."""
    booking_id = conn.execute("SELECT booking_id FROM case_ WHERE id = %s", (case_id,)).fetchone()[0]
    flight_id = conn.execute(
        "INSERT INTO flight (flight_number, direction, airport_code, scheduled_time) "
        "VALUES ('6H999', 'A', 'TLV', %s) RETURNING id",
        (datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc),),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO segment (booking_id, flight_id, leg, status) VALUES (%s, %s, 'return', %s)",
        (booking_id, flight_id, status),
    )
    conn.commit()
    return flight_id
