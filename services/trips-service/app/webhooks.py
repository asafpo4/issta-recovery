"""The airline webhook: suppliers-sim tells trips-service that a flight is cancelled (CNL)."""

import secrets
from collections.abc import Iterator
from datetime import timedelta
from functools import lru_cache
from typing import Literal

import psycopg
from botocore.client import BaseClient
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from app.config import get_settings
from app.db import connect
from app.disruptions import record_disruption
from app.jobs import JobSendError, send_disruption_job
from app.queue import get_sqs_client

router = APIRouter(prefix="/webhooks", tags=["webhooks"])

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

    type: Literal["CNL"]
    flight_number: str = Field(min_length=1)
    direction: Direction
    scheduled_time: AwareDatetime  # UTC only, see validate_utc
    notice_at: AwareDatetime  # UTC only, see validate_utc

    @field_validator("scheduled_time", "notice_at")
    @classmethod
    def validate_utc(cls, value):
        # One flight, one moment: a time with another offset is refused, not converted.
        if value.utcoffset() != timedelta(0):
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


@router.post("/airline", dependencies=[Depends(verify_webhook_key)])
def receive_airline_notice(
    notice: AirlineNotice,
    conn: psycopg.Connection = Depends(get_db),
    sqs: BaseClient = Depends(get_sqs),
) -> JSONResponse:
    # 1. Record. This commits the disruption and its cases before anything else happens.
    recording = record_disruption(
        conn,
        flight_number=notice.flight_number,
        direction=notice.direction,
        scheduled_time=notice.scheduled_time,
        notice_at=notice.notice_at,
    )
    # 2. Send the job, outside any transaction, only when it was never sent:
    #    a new disruption, or a duplicate whose earlier send failed. ignored has no disruption.
    if recording.answer != "ignored" and not recording.job_sent:
        try:
            send_disruption_job(conn, sqs, get_settings(), recording.disruption_id)
        except JobSendError:
            # The disruption and its cases stay committed. A repeat webhook sends the job again.
            raise HTTPException(status_code=502, detail="The job queue did not accept the job") from None
    # 3. Answer. accepted = new, 202. duplicate and ignored are both 200, with the word in the body.
    status = 202 if recording.answer == "accepted" else 200
    return JSONResponse(status_code=status, content={"status": recording.answer})
