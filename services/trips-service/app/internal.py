"""Internal endpoints: only agent-service calls them, with the internal key."""

import secrets
from datetime import datetime, timezone
from typing import Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict

from app.config import get_settings
from app.offers import CaseConflict, CaseNotFound, OfferExpired, OffersBody, store_offers
from app.webhooks import get_db

router = APIRouter(prefix="/internal", tags=["internal"])


def verify_internal_key(request: Request) -> None:
    # Runs before the handler. A missing header counts as an empty key, which never matches.
    provided = request.headers.get("X-Internal-Key", "")
    expected = get_settings().internal_key.get_secret_value()
    # compare_digest takes bytes and runs in the same time for every value. The key is never put in a message.
    if not secrets.compare_digest(provided.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Missing or wrong internal key")


def get_now() -> datetime:
    # A dependency, so tests can fix the clock.
    return datetime.now(timezone.utc)


@router.post("/cases/{case_id}/offers", dependencies=[Depends(verify_internal_key)])
def post_case_offers(
    case_id: int,
    body: OffersBody,
    conn: psycopg.Connection = Depends(get_db),
    now: datetime = Depends(get_now),
) -> JSONResponse:
    try:
        result = store_offers(conn, case_id, body.offers, now, get_settings().public_base_url, body.explanation)
    except CaseNotFound:
        raise HTTPException(status_code=404, detail="Case not found") from None
    except CaseConflict:
        raise HTTPException(status_code=409, detail="The case cannot take offers now") from None
    except OfferExpired:
        raise HTTPException(status_code=422, detail="An alternative has already expired") from None
    # The answer never carries the token: the traveler gets it only in the notification.
    if result.status == "duplicate":
        return JSONResponse(status_code=200, content={"status": "duplicate"})
    return JSONResponse(status_code=201, content={"status": "stored", "case_status": result.case_status})


class PlanBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: dict[str, Any]  # written and read only by agent-service: trips-service just keeps it


@router.get("/disruptions/{disruption_id}/plan", dependencies=[Depends(verify_internal_key)])
def get_plan(disruption_id: int, conn: psycopg.Connection = Depends(get_db)) -> dict:
    """The saved plan (or null), and the cases that are still OPEN: the job message may be out of date."""
    with conn.transaction():
        row = conn.execute("SELECT plan FROM disruption WHERE id = %s", (disruption_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Disruption not found")
        cases = conn.execute(
            "SELECT id FROM case_ WHERE disruption_id = %s AND status = 'OPEN' ORDER BY id", (disruption_id,)
        ).fetchall()
    return {"plan": row[0], "open_case_ids": [case_id for (case_id,) in cases]}


@router.put("/disruptions/{disruption_id}/plan", dependencies=[Depends(verify_internal_key)])
def put_plan(disruption_id: int, body: PlanBody, conn: psycopg.Connection = Depends(get_db)) -> dict:
    """Save the plan unless there is one. Answers the stored plan, which the caller must follow."""
    with conn.transaction():
        # COALESCE keeps the first one, also when two deliveries of the job save at the same moment.
        row = conn.execute(
            "UPDATE disruption SET plan = COALESCE(plan, %s) WHERE id = %s RETURNING plan",
            (Jsonb(body.plan), disruption_id),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Disruption not found")
    return {"plan": row[0]}
