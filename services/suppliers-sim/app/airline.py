"""The airline: cancels a flight and tells trips-service with the CNL webhook.

It also reports a new departure time with TIM (the same webhook, plus new_time). TIM changes no seats here.

Webhook contract (trips-service builds the receiving side in step 3.2 from this):
  POST {TRIPS_WEBHOOK_URL}   header X-Webhook-Key = the shared secret
  body {"type": "CNL", "flight_number", "direction", "scheduled_time", "notice_at"}
  answers: 202 {"status": "accepted"}, 200 {"status": "duplicate"} or {"status": "ignored"}
"""

from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Literal

import httpx2
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, Field

from app.config import get_settings
from app.db import connect
from app.errors import get_request_id
from app.seats import Direction

router = APIRouter(prefix="/airline", tags=["airline"])

WEBHOOK_TIMEOUT_SECONDS = 10  # the demo button must not hang when trips-service is stuck
TRIPS_ANSWERS = {"accepted", "duplicate", "ignored"}


class CancellationIn(BaseModel):
    flight_number: str = Field(min_length=1)
    direction: Direction
    scheduled_time: AwareDatetime  # a naive datetime is rejected with 422


class AirlineNotice(BaseModel):
    """The JSON body of the webhook."""

    type: Literal["CNL", "TIM"]
    flight_number: str
    direction: Direction
    scheduled_time: AwareDatetime
    notice_at: AwareDatetime
    new_time: AwareDatetime | None = None  # TIM only; left out of a CNL body


class DelayIn(CancellationIn):
    new_time: AwareDatetime  # the new departure time, later or earlier


class CancellationOut(BaseModel):
    flight_number: str
    direction: Direction
    scheduled_time: AwareDatetime
    notice_at: AwareDatetime
    trips_answer: str


def get_now() -> datetime:
    """The current moment. A dependency, so a test can replace it with a fixed time."""
    return datetime.now(timezone.utc)


def get_http_client() -> Iterator[httpx2.Client]:
    """The HTTP client for one request. A test replaces it with a client on a MockTransport."""
    with httpx2.Client(timeout=WEBHOOK_TIMEOUT_SECONDS) as client:
        yield client


def save_cancellation(flight: CancellationIn, now: datetime) -> datetime:
    """Mark the flight as cancelled and return the notice moment. Safe to repeat.

    COALESCE keeps the first moment: a second call changes nothing. No row means
    the flight has no seat block (404). The transaction is committed when this
    function returns, before any HTTP call.
    """
    with connect() as conn:
        with conn.transaction():
            row = conn.execute(
                """
                UPDATE seat_block SET cancelled_at = COALESCE(cancelled_at, %s)
                WHERE flight_number = %s AND direction = %s AND scheduled_time = %s
                RETURNING cancelled_at
                """,
                (now, flight.flight_number, flight.direction, flight.scheduled_time),
            ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="No seat block for this flight")
    return row[0].astimezone(timezone.utc)


def build_notice(flight: CancellationIn, notice_at: datetime) -> AirlineNotice:
    """The webhook body: the flight in UTC and the moment of the notice."""
    return AirlineNotice(
        type="CNL",
        flight_number=flight.flight_number,
        direction=flight.direction,
        scheduled_time=flight.scheduled_time.astimezone(timezone.utc),
        notice_at=notice_at,
    )


def send_webhook(client: httpx2.Client, notice: AirlineNotice, request_id: str) -> str:
    """Send the notice to trips-service and return its status word. Any failure becomes a 502."""
    settings = get_settings()
    headers = {"X-Webhook-Key": settings.webhook_key.get_secret_value(), "X-Request-ID": request_id}
    try:
        response = client.post(settings.trips_webhook_url, json=notice.model_dump(mode="json", exclude_none=True), headers=headers)
    except httpx2.HTTPError:
        raise HTTPException(status_code=502, detail="trips-service could not be reached")
    if response.status_code not in (200, 202):
        raise HTTPException(status_code=502, detail=f"trips-service answered {response.status_code}")
    try:
        answer = response.json()["status"]
    except (ValueError, KeyError, TypeError):
        answer = None
    if answer not in TRIPS_ANSWERS:
        raise HTTPException(status_code=502, detail="trips-service gave an answer we do not understand")
    return answer


@router.post("/cancellations")
def cancel_flight(
    body: CancellationIn,
    request: Request,
    client: httpx2.Client = Depends(get_http_client),
    now: datetime = Depends(get_now),
) -> CancellationOut:
    """The airline cancels a flight: save it, then tell trips-service. Pressing twice is safe."""
    notice_at = save_cancellation(body, now)
    notice = build_notice(body, notice_at)
    answer = send_webhook(client, notice, get_request_id(request))
    return CancellationOut(
        flight_number=notice.flight_number,
        direction=notice.direction,
        scheduled_time=notice.scheduled_time,
        notice_at=notice.notice_at,
        trips_answer=answer,
    )


class DelayOut(BaseModel):
    flight_number: str
    direction: Direction
    scheduled_time: AwareDatetime
    new_time: AwareDatetime
    notice_at: AwareDatetime
    trips_answer: str


@router.post("/delays")
def delay_flight(
    body: DelayIn,
    request: Request,
    client: httpx2.Client = Depends(get_http_client),
    now: datetime = Depends(get_now),
) -> DelayOut:
    """The airline changes a departure time and tells trips-service. Nothing is stored here: trips-service
    decides what the change means, and blocks the seats itself when it must."""
    notice = AirlineNotice(
        type="TIM",
        flight_number=body.flight_number,
        direction=body.direction,
        scheduled_time=body.scheduled_time.astimezone(timezone.utc),
        notice_at=now,
        new_time=body.new_time.astimezone(timezone.utc),
    )
    answer = send_webhook(client, notice, get_request_id(request))
    return DelayOut(**notice.model_dump(exclude={"type"}), trips_answer=answer)
