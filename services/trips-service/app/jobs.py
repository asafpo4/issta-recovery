"""The job of one disruption: read from the database, sent to the queue, then marked as sent.

The handler (app/webhooks.py) calls send_disruption_job after record_disruption has committed:
1. build_job reads the disruption, its flight and its cases in its own transaction, which it commits.
2. queue.send_job sends the JSON. No transaction is open during the send.
3. The UPDATE sets job_sent_at in its own transaction, only where it is still NULL.

The job is a snapshot taken at send time. It does not say whether a booking is still ACTIVE
later. trips-service must check that when the traveler chooses (PR 5).

At-least-once, accepted: two webhooks for the same flight at the very same moment can both see
job_sent_at NULL and both send the job. The consumer (PR 4) is idempotent by case and flight,
so the second job changes nothing.
"""

import logging
from datetime import datetime, timezone
from typing import Any

import psycopg
from botocore.client import BaseClient
from botocore.exceptions import BotoCoreError, ClientError
from psycopg.pq import TransactionStatus

from app import queue
from app.config import Settings

logger = logging.getLogger(__name__)

JOB_VERSION = 1

READ_DISRUPTION = """
    SELECT d.id, d.type, d.notice_at, d.new_time, f.flight_number, f.direction, f.airport_code, f.scheduled_time
    FROM disruption d
    JOIN flight f ON f.id = d.flight_id
    WHERE d.id = %s
"""

# One row per case. The leg is the segment of this booking on the disrupted flight.
# LEFT JOIN: a flight-only booking has no hotel stay.
READ_CASES = """
    SELECT c.id, c.status, c.booking_id, b.passenger_count, b.package_price, s.leg,
           h.check_in, h.check_out, h.nightly_price, h.free_cancel_until
    FROM case_ c
    JOIN disruption d ON d.id = c.disruption_id
    JOIN booking b ON b.id = c.booking_id
    JOIN segment s ON s.booking_id = c.booking_id AND s.flight_id = d.flight_id
    LEFT JOIN hotel_stay h ON h.booking_id = c.booking_id
    WHERE c.disruption_id = %s
    ORDER BY c.id
"""

MARK_SENT = "UPDATE disruption SET job_sent_at = now() WHERE id = %s AND job_sent_at IS NULL"


class JobSendError(Exception):
    """The queue did not take the job. The message never carries the queue URL or a key."""


def utc_text(value: datetime) -> str:
    # One time format for the job: UTC with a Z, never an offset.
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _case_body(case_id, status, booking_id, passenger_count, package_price, leg,
               check_in, check_out, nightly_price, free_cancel_until) -> dict[str, Any]:
    body = {
        "case_id": case_id,
        "status": status,
        "booking_id": booking_id,
        "passenger_count": passenger_count,
        "package_price": str(package_price),  # text, never a float: money stays exact
        "leg": leg,
    }
    if check_in is not None:  # only a booking with a hotel
        body["hotel"] = {
            "check_in": check_in.isoformat(),
            "check_out": check_out.isoformat(),
            "nightly_price": str(nightly_price),
            "free_cancel_until": free_cancel_until.isoformat(),
        }
    return body


def build_job(conn: psycopg.Connection, disruption_id: int) -> dict[str, Any]:
    """The job body for one disruption (format version 1). Reads only; the connection is idle after."""
    # The reads run in their own transaction. Without it, the connection would stay in a
    # transaction and the later UPDATE would only be a savepoint, never committed.
    with conn.transaction():
        disruption = conn.execute(READ_DISRUPTION, (disruption_id,)).fetchone()
        cases = conn.execute(READ_CASES, (disruption_id,)).fetchall()
    row_id, type_, notice_at, new_time, flight_number, direction, airport_code, scheduled_time = disruption
    job = {
        "version": JOB_VERSION,
        "type": type_,  # the stored disruption type, not the webhook code "CNL"
        "disruption_id": row_id,
        "flight": {
            "flight_number": flight_number,
            "direction": direction,
            "airport_code": airport_code,
            "scheduled_time": utc_text(scheduled_time),
        },
        "notice_at": utc_text(notice_at),
        "cases": [_case_body(*row) for row in cases],
    }
    if new_time is not None:  # only a delay: a cancellation job keeps its exact format
        job["new_time"] = utc_text(new_time)
    return job


def send_disruption_job(
    conn: psycopg.Connection, sqs: BaseClient, settings: Settings, disruption_id: int
) -> None:
    """Send the job of a committed disruption, then mark it. Raises JobSendError if the queue fails."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError("send_disruption_job needs a connection with no open transaction")

    job = build_job(conn, disruption_id)
    try:
        queue.send_job(sqs, job, settings)
    except (BotoCoreError, ClientError) as exc:
        # Only the exception class is logged: its text can contain the queue URL.
        logger.warning("job for disruption %s not sent: %s", disruption_id, type(exc).__name__)
        raise JobSendError("the job queue did not accept the job") from None

    # Its own transaction, committed when the block ends. A repeat webhook sends again only while this is NULL.
    with conn.transaction():
        conn.execute(MARK_SENT, (disruption_id,))
