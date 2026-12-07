"""Disruptions: one per flight, stored idempotently. The database decides new versus duplicate.

Rules of a later report on the same flight:
- After DELAY_2H, a CANCELLED or a delay of 5h replaces it: the cases are handled as new.
- After EARLY or a delay of 5h, a CANCELLED adds one notice per case, once. No new offers.
- After a delay of 8h or more (stored as CANCELLED with a new_time), a REAL cancellation (a CNL notice or the
  feed's cancelled status) adds one notice per case, once. Another delay report is never read as one.
- Nothing else replaces anything: the first stored disruption stays, as the spec says.
"""

from dataclasses import dataclass
from datetime import datetime

import psycopg
from psycopg.pq import TransactionStatus

from app.cases import (
    add_cancel_notice,
    open_cases,
    open_conflict_cases,
    open_delayed_cases,
    open_departed_cases,
    open_early_cases,
    open_informed_cases,
    reopen_informed_cases,
)
from app.feed import CANCELLED, CONFLICT, DELAY_2H, DELAY_5H, DELAY_5H_DEPARTED, EARLY

AIRLINE_WEBHOOK = "AIRLINE_WEBHOOK"
FEED = "FEED"

# A flight counts when at least one of its legs belongs to an active booking.
FIND_FLIGHT_WITH_BOOKINGS = """
    SELECT f.id
    FROM flight f
    JOIN segment s ON s.flight_id = f.id
    JOIN booking b ON b.id = s.booking_id
    WHERE f.flight_number = %s AND f.direction = %s AND f.scheduled_time = %s
      AND b.status = 'ACTIVE'
    LIMIT 1
"""

# A flight delayed 8h or more whose travelers may all have moved to the delayed flight: it has no active leg left,
# but a real cancellation of it must still be heard.
FIND_DELAYED_FLIGHT = """
    SELECT f.id
    FROM flight f
    JOIN disruption d ON d.flight_id = f.id
    WHERE f.flight_number = %s AND f.direction = %s AND f.scheduled_time = %s
      AND d.type = 'CANCELLED' AND d.new_time IS NOT NULL
"""

# Returns a row only when the disruption is new. A second insert for the same flight does nothing.
INSERT_DISRUPTION = """
    INSERT INTO disruption (flight_id, type, source, notice_at, new_time)
    VALUES (%s, %s, %s, %s, %s)
    ON CONFLICT (flight_id) DO NOTHING
    RETURNING id
"""

# The disruption of a flight, new or old: its id, type, whether its job was sent, and its stored new time.
SELECT_DISRUPTION = "SELECT id, type, job_sent_at, new_time FROM disruption WHERE flight_id = %s"

# A report that replaces a delay of 2h (new_time is NULL for a cancellation).
REPLACE_DISRUPTION = "UPDATE disruption SET type = %s, source = %s, notice_at = %s, new_time = %s WHERE id = %s"

JOB_TYPES = (CANCELLED, DELAY_5H)  # the types that send a job to agent-service


@dataclass(frozen=True)
class Recording:
    """What record_disruption did. answer is "accepted", "duplicate" or "ignored"."""

    answer: str
    disruption_id: int | None  # None when ignored: there is no disruption
    job_sent: bool  # True when no job is needed or it was sent before; False when the caller must send it
    delayed_to: datetime | None = None  # the stored new time of a delay of 8h or more, else None


def _open_cases_for(conn: psycopg.Connection, disruption_id: int, flight_id: int, disruption_type: str) -> None:
    if disruption_type == CANCELLED:
        open_cases(conn, disruption_id, flight_id)
    elif disruption_type == CONFLICT:
        open_conflict_cases(conn, disruption_id, flight_id)
    elif disruption_type == DELAY_2H:
        open_informed_cases(conn, disruption_id, flight_id)
    elif disruption_type == EARLY:
        open_early_cases(conn, disruption_id, flight_id)
    elif disruption_type == DELAY_5H:
        open_delayed_cases(conn, disruption_id, flight_id)
    elif disruption_type == DELAY_5H_DEPARTED:
        open_departed_cases(conn, disruption_id, flight_id)
    else:
        raise ValueError(f"no cases for disruption type {disruption_type}")


def record_disruption(
    conn: psycopg.Connection,
    *,
    flight_number: str,
    direction: str,
    scheduled_time: datetime,
    notice_at: datetime,
    disruption_type: str = CANCELLED,
    source: str = AIRLINE_WEBHOOK,
    new_time: datetime | None = None,
    cancel_reported: bool = False,
) -> Recording:
    """Store one report about a flight. Returns a Recording (answer, disruption id, job_sent, delayed_to).

    cancel_reported: the report itself says the flight is cancelled (CNL, or the feed's status). A delay of 8h or
    more also has the type CANCELLED, but not this flag.

    The transaction is committed before this function returns, so the caller can answer only after the row is
    safe. The connection must have no open transaction. This function never sends the job: the handler does.
    """
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError("record_disruption needs a connection with no open transaction")

    with conn.transaction():  # commits when this block ends
        key = (flight_number, direction, scheduled_time)
        flight = conn.execute(FIND_FLIGHT_WITH_BOOKINGS, key).fetchone()
        if flight is None and cancel_reported:
            flight = conn.execute(FIND_DELAYED_FLIGHT, key).fetchone()
        if flight is None:
            return Recording(answer="ignored", disruption_id=None, job_sent=False)
        flight_id = flight[0]

        inserted = conn.execute(
            INSERT_DISRUPTION, (flight_id, disruption_type, source, notice_at, new_time)
        ).fetchone()
        if inserted is not None:
            disruption_id, stored_type, job_sent_at, stored_time = inserted[0], disruption_type, None, new_time
            # An exception here rolls back the disruption row too: one unit.
            _open_cases_for(conn, disruption_id, flight_id, disruption_type)
            answer = "accepted"
        else:
            disruption_id, stored_type, job_sent_at, stored_time = conn.execute(
                SELECT_DISRUPTION, (flight_id,)
            ).fetchone()
            answer = "duplicate"
            if stored_type == DELAY_2H and disruption_type in (CANCELLED, DELAY_5H, DELAY_5H_DEPARTED):
                conn.execute(REPLACE_DISRUPTION, (disruption_type, source, notice_at, new_time, disruption_id))
                reopen_informed_cases(
                    conn,
                    disruption_id,
                    flight_id,
                    departed=disruption_type == DELAY_5H_DEPARTED,
                    delayed=disruption_type != CANCELLED,
                )
                # Also opens a case for a booking that had none, and marks the legs.
                _open_cases_for(conn, disruption_id, flight_id, disruption_type)
                stored_type, job_sent_at, stored_time, answer = disruption_type, None, new_time, "accepted"
            elif stored_type in (EARLY, DELAY_5H, DELAY_5H_DEPARTED) and disruption_type == CANCELLED:
                if add_cancel_notice(conn, disruption_id, flight_id):
                    answer = "accepted"
            elif stored_type == CANCELLED and stored_time is not None and cancel_reported:
                if add_cancel_notice(conn, disruption_id, flight_id, delayed_to=stored_time):
                    answer = "accepted"

    # Only some types have a job, and it is sent once. The STORED type decides.
    job_sent = stored_type not in JOB_TYPES or job_sent_at is not None
    delayed_to = stored_time if stored_type == CANCELLED else None
    return Recording(answer=answer, disruption_id=disruption_id, job_sent=job_sent, delayed_to=delayed_to)
