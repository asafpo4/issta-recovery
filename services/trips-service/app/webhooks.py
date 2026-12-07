"""The two ways trips-service hears about a flight, both with the same secret key.

POST /webhooks/airline: suppliers-sim, as the airline, reports a cancelled flight (CNL).
POST /webhooks/flight-status: the flight-watcher posts the rows of the data.gov.il feed (FR1).
"""

import logging
import secrets
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Literal

import httpx2
import psycopg
from botocore.client import BaseClient
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.config import get_settings
from app.db import connect
from app.disruptions import FEED, record_disruption
from app.feed import (
    CANCELLED,
    CONFLICT,
    DELAY_2H,
    DELAY_5H,
    DELAY_5H_DEPARTED,
    EARLY,
    NONE,
    FeedFlight,
    classify,
    departed_kind,
    normalize,
)
from app.jobs import JobSendError, send_disruption_job
from app.queue import get_sqs_client
from app.suppliers import BlockCancelError, cancel_block, delayed_block, get_suppliers_client

router = APIRouter(prefix="/webhooks", tags=["webhooks"])
log = logging.getLogger(__name__)

MAX_FEED_ROWS = 1000  # the watcher asks data.gov.il for at most this many

Direction = Literal["D", "A"]


def verify_webhook_key(request: Request) -> None:
    # Runs before the handler. A missing header counts as an empty key, which never matches.
    provided = request.headers.get("X-Webhook-Key", "")
    expected = get_settings().webhook_key.get_secret_value()
    # compare_digest takes bytes and runs in the same time for every value, so the key cannot
    # be guessed from timing. The key is never put in the error message.
    if not secrets.compare_digest(provided.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Missing or wrong webhook key")


class AirlineNotice(BaseModel):
    """The JSON body that suppliers-sim sends. Unknown fields are refused."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["CNL", "TIM"]  # cancelled, or a new departure time
    flight_number: str = Field(min_length=1)
    direction: Direction
    scheduled_time: AwareDatetime  # UTC only, see validate_utc
    notice_at: AwareDatetime  # UTC only, see validate_utc
    new_time: AwareDatetime | None = None  # TIM only, UTC

    @model_validator(mode="after")
    def new_time_belongs_to_tim(self):
        if (self.type == "TIM") != (self.new_time is not None):
            raise ValueError("new_time is required for TIM and not allowed for CNL")
        return self

    @field_validator("scheduled_time", "notice_at", "new_time")
    @classmethod
    def validate_utc(cls, value):
        # One flight, one moment: a time with another offset is refused, not converted.
        if value is not None and value.utcoffset() != timedelta(0):
            raise ValueError("must be in UTC (ends with Z)")
        return value


def get_db() -> Iterator[psycopg.Connection]:
    # One connection per request. This only closes it: record_disruption commits before it
    # returns, so nothing is left to commit here. close() also drops any uncommitted work.
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


@lru_cache
def get_sqs() -> BaseClient:
    # One boto3 client per process. Tests replace this with a moto client.
    return get_sqs_client(get_settings())


def get_received_at() -> datetime:
    # The moment we learned of a report: the notice time of the feed, and the clock of the "departed" rule.
    return datetime.now(timezone.utc)


def kind_of_time_change(notice: AirlineNotice, now: datetime) -> tuple[str | None, datetime | None]:
    """(disruption type, new time to store) of a TIM: the thresholds of the feed, and the departed rule."""
    minutes = int((notice.new_time - notice.scheduled_time).total_seconds() // 60)
    kind = classify(FeedFlight(notice.flight_number, notice.direction, notice.scheduled_time, NONE, minutes))
    if kind is None:
        return None, None
    if kind == CANCELLED:  # 8h or more: the new time is kept only while the flight has not left
        return kind, notice.new_time if notice.new_time > now else None
    return departed_kind(kind, notice.new_time, now), notice.new_time


# What the private block needs, from the STORED disruption: a later report may name another time, and a delay of
# under 8h also stores a new_time but must get no block. The seats are those of every affected booking.
DELAYED_FLIGHT = """
    SELECT f.flight_number, f.direction, f.airport_code, d.new_time, SUM(b.passenger_count)
    FROM disruption d
    JOIN flight f ON f.id = d.flight_id
    JOIN case_ c ON c.disruption_id = d.id
    JOIN booking b ON b.id = c.booking_id
    WHERE d.id = %s AND d.type = %s AND d.new_time > %s
    GROUP BY f.id, d.id
"""


def block_delayed_flight(
    conn: psycopg.Connection, suppliers: httpx2.Client, disruption_id: int, now: datetime
) -> None:
    """Make the private seat block of a flight delayed 8h or more. Safe to repeat. Raises BlockCancelError."""
    with conn.transaction():  # ends before the call
        row = conn.execute(DELAYED_FLIGHT, (disruption_id, CANCELLED, now)).fetchone()
    if row is not None:
        delayed_block(suppliers, *row)


@router.post("/airline", dependencies=[Depends(verify_webhook_key)])
def receive_airline_notice(
    notice: AirlineNotice,
    conn: psycopg.Connection = Depends(get_db),
    sqs: BaseClient = Depends(get_sqs),
    suppliers: httpx2.Client = Depends(get_suppliers_client),
    now: datetime = Depends(get_received_at),
) -> JSONResponse:
    kind, new_time = CANCELLED, None
    if notice.type == "TIM":
        kind, new_time = kind_of_time_change(notice, now)
        if kind is None:  # under 2h late, or 5h early or less: nothing to do
            return JSONResponse(status_code=200, content={"status": "ignored"})
    # 1. Record. This commits the disruption and its cases before anything else happens.
    recording = record_disruption(
        conn,
        flight_number=notice.flight_number,
        direction=notice.direction,
        scheduled_time=notice.scheduled_time,
        notice_at=notice.notice_at,
        disruption_type=kind,
        new_time=new_time,
        cancel_reported=notice.type == "CNL",
    )
    # 2. A TIM of 5h or more: block the flight's seats before any job. (For a CNL the airline did it already.)
    if notice.type == "TIM" and kind in (CANCELLED, DELAY_5H, DELAY_5H_DEPARTED):
        try:
            cancel_block(suppliers, notice.flight_number, notice.direction, notice.scheduled_time)
        except BlockCancelError as exc:
            log.warning("airline TIM: seat block not marked: %s", exc)
            raise HTTPException(status_code=502, detail="suppliers-sim did not block the seats") from None
    # A delay of 8h or more: its private block, before the job. A real cancellation after it: cancel that block, on
    # EVERY such report, so a call that failed is made again.
    try:
        if notice.type == "CNL" and recording.delayed_to is not None:
            cancel_block(suppliers, notice.flight_number, notice.direction, recording.delayed_to)
        elif new_time is not None and recording.disruption_id is not None:
            block_delayed_flight(conn, suppliers, recording.disruption_id, now)
    except BlockCancelError as exc:
        log.warning("airline notice: delayed seat block not updated: %s", exc)
        raise HTTPException(status_code=502, detail="suppliers-sim did not block the seats") from None
    # 3. Send the job, outside any transaction, only when it was never sent:
    #    a new disruption, or a duplicate whose earlier send failed. ignored has no disruption.
    if recording.answer != "ignored" and not recording.job_sent:
        try:
            send_disruption_job(conn, sqs, get_settings(), recording.disruption_id)
        except JobSendError:
            # The disruption and its cases stay committed. A repeat webhook sends the job again.
            raise HTTPException(status_code=502, detail="The job queue did not accept the job") from None
    # 4. Answer. accepted = new, 202. duplicate and ignored are both 200, with the word in the body.
    status = 202 if recording.answer == "accepted" else 200
    return JSONResponse(status_code=status, content={"status": recording.answer})


class FeedRows(BaseModel):
    """The body of the watcher. The rows are not checked here: normalize() skips and counts a dirty one."""

    model_config = ConfigDict(extra="forbid")

    rows: list[Any] = Field(max_length=MAX_FEED_ROWS)


@router.post("/flight-status", dependencies=[Depends(verify_webhook_key)])
def receive_flight_status(
    body: FeedRows,
    conn: psycopg.Connection = Depends(get_db),
    sqs: BaseClient = Depends(get_sqs),
    suppliers: httpx2.Client = Depends(get_suppliers_client),
    now: datetime = Depends(get_received_at),
) -> dict[str, int]:
    """The same feed arrives every 15 minutes, so every step here is safe to repeat."""
    flights, skipped = normalize(body.rows)
    counts = {
        "rows": len(body.rows),
        "skipped": skipped,
        "flights": len(flights),
        "accepted": 0,
        "duplicate": 0,
        "ignored": 0,
        "conflicts": 0,
        "delayed_2h": 0,
    }
    disrupted, unsent = [], []
    to_create, to_cancel = [], []  # private blocks of delayed flights

    # 1. Record. Each flight is committed on its own.
    for flight in flights:
        kind = classify(flight)
        if kind is None:
            continue
        new_time = None
        # The new departure time: ticket time plus the delay. A delay of 8h or more is CANCELLED with no
        # cancelled row (verdict NONE).
        delay_8h = kind == CANCELLED and flight.verdict == NONE
        if kind in (DELAY_2H, DELAY_5H, EARLY) or delay_8h:
            new_time = flight.scheduled_time + timedelta(minutes=flight.delay_minutes)
        kind = departed_kind(kind, new_time, now)
        if delay_8h and new_time <= now:  # it already left: a plain cancellation
            new_time = None
        if kind == DELAY_2H:
            counts["delayed_2h"] += 1
        if kind == CONFLICT:
            counts["conflicts"] += 1
        # Nobody is moved onto these. A delay of 2h and an early departure stay bookable.
        if kind in (CANCELLED, CONFLICT, DELAY_5H, DELAY_5H_DEPARTED):
            disrupted.append(flight)
        recording = record_disruption(
            conn,
            flight_number=flight.flight_number,
            direction=flight.direction,
            scheduled_time=flight.scheduled_time,
            notice_at=now,
            disruption_type=kind,
            source=FEED,
            new_time=new_time,
            cancel_reported=flight.verdict == CANCELLED,
        )
        counts[recording.answer] += 1
        if recording.answer != "ignored" and not recording.job_sent:
            unsent.append(recording.disruption_id)
        if flight.verdict == CANCELLED and recording.delayed_to is not None:
            to_cancel.append((flight.flight_number, flight.direction, recording.delayed_to))
        elif delay_8h and new_time is not None and recording.disruption_id is not None:
            to_create.append(recording.disruption_id)

    # 2. Block the seats of EVERY reported flight (with or without our bookings) before any job is sent,
    #    so agent-service can never offer one of them as an alternative to another.
    try:
        for flight in disrupted:
            cancel_block(suppliers, flight.flight_number, flight.direction, flight.scheduled_time)
        for key in to_cancel:
            cancel_block(suppliers, *key)
        for disruption_id in to_create:
            block_delayed_flight(conn, suppliers, disruption_id, now)
    except BlockCancelError as exc:
        # No job was sent. The disruptions stay committed, and the next run does the rest.
        log.warning("flight-status: seat blocks not marked: %s", exc)
        raise HTTPException(status_code=502, detail="suppliers-sim did not block the seats") from None

    # 3. Send the jobs. One failure does not stop the others.
    failed = 0
    for disruption_id in unsent:
        try:
            send_disruption_job(conn, sqs, get_settings(), disruption_id)
        except JobSendError:
            failed += 1
    log.info("flight-status: %s jobs_failed=%s", counts, failed)
    if failed:
        raise HTTPException(status_code=502, detail="The job queue did not accept every job")
    return counts
