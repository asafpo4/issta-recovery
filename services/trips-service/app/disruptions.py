"""Disruptions: one per flight, stored idempotently. The database decides new versus duplicate."""

from dataclasses import dataclass
from datetime import datetime

import psycopg
from psycopg.pq import TransactionStatus

from app.cases import open_cases, open_conflict_cases
from app.feed import CANCELLED, CONFLICT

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

# Returns a row only when the disruption is new. A second insert for the same flight does nothing.
INSERT_DISRUPTION = """
    INSERT INTO disruption (flight_id, type, source, notice_at)
    VALUES (%s, %s, %s, %s)
    ON CONFLICT (flight_id) DO NOTHING
    RETURNING id
"""

# The disruption of a flight, new or old: the handler needs its id and whether its job was sent.
SELECT_DISRUPTION = "SELECT id, type, job_sent_at FROM disruption WHERE flight_id = %s"


@dataclass(frozen=True)
class Recording:
    """What record_disruption did. answer is "accepted", "duplicate" or "ignored"."""

    answer: str
    disruption_id: int | None  # None when ignored: there is no disruption
    job_sent: bool  # True when no job must be sent: it was sent before, or the disruption is a CONFLICT


def record_disruption(
    conn: psycopg.Connection,
    *,
    flight_number: str,
    direction: str,
    scheduled_time: datetime,
    notice_at: datetime,
    disruption_type: str = CANCELLED,
    source: str = AIRLINE_WEBHOOK,
) -> Recording:
    """Store the disruption (CANCELLED or CONFLICT) of one flight. Returns a Recording (answer, disruption id, job_sent).

    The transaction is committed before this function returns, so the caller can answer
    only after the row is safe. The connection must have no open transaction, otherwise
    the commit would not commit this work. This function never sends the job: the handler does.

    A new disruption also opens its cases (app/cases.py) in the same transaction. A duplicate
    opens nothing, because the disruption insert did nothing. The first disruption of a flight is
    final, whatever its type.
    """
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError("record_disruption needs a connection with no open transaction")

    with conn.transaction():  # commits when this block ends, before the return below
        flight = conn.execute(FIND_FLIGHT_WITH_BOOKINGS, (flight_number, direction, scheduled_time)).fetchone()
        inserted = None
        disruption = None
        if flight is not None:
            inserted = conn.execute(INSERT_DISRUPTION, (flight[0], disruption_type, source, notice_at)).fetchone()
            if inserted is not None:
                # An exception here rolls back the disruption row too: one unit.
                opener = open_conflict_cases if disruption_type == CONFLICT else open_cases
                opener(conn, inserted[0], flight[0])
            disruption = conn.execute(SELECT_DISRUPTION, (flight[0],)).fetchone()  # new or old row

    if flight is None:
        return Recording(answer="ignored", disruption_id=None, job_sent=False)
    disruption_id, stored_type, job_sent_at = disruption
    answer = "accepted" if inserted is not None else "duplicate"
    # A CONFLICT never gets a job: its traveler is already asked to call, and agent-service only plans
    # cancellations. The STORED type decides, so a later webhook or feed cannot change that.
    job_sent = job_sent_at is not None or stored_type == CONFLICT
    return Recording(answer=answer, disruption_id=disruption_id, job_sent=job_sent)
