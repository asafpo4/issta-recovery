"""POST /internal/execute: trips-service asks agent-service to run the traveler's choice."""

import logging
import secrets

import httpx2
from fastapi import APIRouter, Depends, HTTPException, Request

from app.config import get_settings
from app.errors import error_response, get_request_id
from app.saga import ExecuteBody, execute_choice
from app.suppliers import HoldConflict, SupplierError

log = logging.getLogger(__name__)

router = APIRouter(prefix="/internal", tags=["internal"])


def verify_internal_key(request: Request) -> None:
    # Runs before the body is read. A missing header counts as an empty key, which never matches.
    provided = request.headers.get("X-Internal-Key", "")
    expected = get_settings().internal_key.get_secret_value()
    # compare_digest takes bytes and runs in the same time for every value. The key is never put in a message.
    if not secrets.compare_digest(provided.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Missing or wrong internal key")


def get_suppliers_client(request: Request) -> httpx2.Client:
    # Set in the lifespan (main.py). A dependency, so tests can put in a client with a mock transport.
    return request.app.state.suppliers_client


@router.post("/execute", dependencies=[Depends(verify_internal_key)])
def execute(body: ExecuteBody, request: Request, client: httpx2.Client = Depends(get_suppliers_client)):
    # A plain "def": FastAPI runs it in a thread, so the blocking client does not stop the server.
    request_id = get_request_id(request)
    try:
        result = execute_choice(client, body, request_id)
    except HoldConflict:
        log.warning("execute case=%s: the hold to confirm is lost (409)", body.case_id)
        return error_response(request, 409, "conflict", "The chosen hold is no longer available", {})
    except SupplierError as exc:
        log.warning("execute case=%s: confirm failed: %s", body.case_id, exc)
        return error_response(request, 502, "bad_gateway", "The supplier could not confirm the hold", {})

    if result.failed_releases or result.hotel_failed:
        # The confirm worked. The details tell the caller what happened, so it can run this again.
        details = {
            "confirmed": result.confirmed,
            "released": list(result.released),
            "failed_releases": result.failed_releases,
        }
        message = "Some holds could not be released"
        if result.hotel_failed:
            details["hotel_failed"] = True
            message = "The hotel reservation could not be changed"
        return error_response(request, 502, "bad_gateway", message, details)
    return {"status": "done", "confirmed": result.confirmed, "released": list(result.released)}
