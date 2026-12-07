"""The client of trips-service: posts the offers of one case.

One function posts, nothing else. A failure raises TripsError, and the message of that error has only a
status code, an error class name or field paths: never the URL, the answer body or the key. There is no
retry here and nothing is logged here: the job fails, its message stays on the queue, and the queue
delivers it again (see consumer.py).
"""

import logging
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal

import httpx2
from pydantic import BaseModel, ConfigDict, PlainSerializer, ValidationError

from app.config import Settings
from app.jobs import UtcDateTime
from app.suppliers import _paths

# The HTTP library logs every request at INFO, WITH the full URL. No URL may reach a log (as in suppliers.py).
for _noisy in ("httpx2", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

CONNECT_TIMEOUT_S = 2
READ_TIMEOUT_S = 5


class TripsError(Exception):
    """trips-service did not accept the offers."""


def _money_text(value: Decimal) -> str:
    # Money goes as text with 2 decimals ("1840.00"), never as a JSON number.
    return str(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _utc_text(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


MoneyText = Annotated[Decimal, PlainSerializer(_money_text, return_type=str)]
TimeText = Annotated[UtcDateTime, PlainSerializer(_utc_text, return_type=str)]  # a time that is not UTC is refused


class HotelPayload(BaseModel):
    """What an offer does to the hotel: trips-service stores it with the offer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    check_in: date  # the wanted reservation
    check_out: date
    late_arrival: bool
    cancelled: bool
    nights_lost: int  # paid nights that will not be used
    extra_nights: int
    returned: MoneyText  # to the traveler, for the nights not used
    cost: MoneyText  # to Issta; the traveler never sees it


class AlternativePayload(BaseModel):
    """One held alternative: the body trips-service's AlternativeOffer expects."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["ALTERNATIVE"] = "ALTERNATIVE"
    flight_number: str
    direction: Literal["D", "A"]
    airport_code: str
    scheduled_time: TimeText
    hold_id: int
    compensation_amount: MoneyText
    expires_at: TimeText
    half_compensation: bool = False  # section 6(b); sent only when True
    hotel: HotelPayload | None = None  # None: flight only


class RefundPayload(BaseModel):
    """The refund offer: trips-service's RefundOffer. It has no expires_at (trips sets it)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["REFUND"] = "REFUND"
    refund_amount: MoneyText
    compensation_amount: MoneyText
    hotel: HotelPayload | None = None


Offer = AlternativePayload | RefundPayload


class TripsAnswer(BaseModel):
    """The answer of trips-service: 201 {"status": "stored", "case_status": ...} or 200 {"status": "duplicate"}."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["stored", "duplicate"]
    case_status: str | None = None


def get_trips_client(settings: Settings) -> httpx2.Client:
    # No network call happens here. Redirects are not followed: a 3xx is an error.
    return httpx2.Client(
        base_url=settings.trips_url,
        timeout=httpx2.Timeout(connect=CONNECT_TIMEOUT_S, read=READ_TIMEOUT_S, write=READ_TIMEOUT_S, pool=CONNECT_TIMEOUT_S),
        follow_redirects=False,
    )


class PlanAnswer(BaseModel):
    """The answer of GET .../plan."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    plan: dict | None
    open_case_ids: list[int]


class StoredPlan(BaseModel):
    """The answer of PUT .../plan."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    plan: dict


def _plan_call(
    client: httpx2.Client, method: str, key: str, disruption_id: int, request_id: str, body: dict | None,
    answer: type[BaseModel],
):
    headers = {"X-Internal-Key": key, "X-Request-ID": request_id}
    try:
        response = client.request(method, f"/internal/disruptions/{disruption_id}/plan", json=body, headers=headers)
    except httpx2.HTTPError as exc:
        raise TripsError(f"trips-service did not answer ({type(exc).__name__})") from None
    if response.status_code != 200:
        raise TripsError(f"trips-service answered status {response.status_code}")
    try:
        return answer.model_validate_json(response.content)
    except ValidationError as exc:
        raise TripsError("trips-service answer is not valid: " + _paths(exc)) from None


def get_plan(client: httpx2.Client, key: str, disruption_id: int, request_id: str) -> PlanAnswer:
    """The saved plan of a disruption and the ids of its cases that are still OPEN. Raises TripsError."""
    return _plan_call(client, "GET", key, disruption_id, request_id, None, PlanAnswer)


def save_plan(client: httpx2.Client, key: str, disruption_id: int, plan: dict, request_id: str) -> dict:
    """Save the plan. Returns the plan trips-service keeps (an earlier one wins). Raises TripsError."""
    return _plan_call(client, "PUT", key, disruption_id, request_id, {"plan": plan}, StoredPlan).plan


def post_offers(
    client: httpx2.Client, key: str, case_id: int, offers: list[Offer], request_id: str, explanation: str | None = None
) -> TripsAnswer:
    """Post the offers of one case. 201 (stored) and 200 (duplicate) are answers; anything else raises TripsError.
    An empty list is valid: trips-service then makes the case CONTACT with no token.
    The explanation (the rights text) is sent only when there is one: the key is absent otherwise."""
    body = {"offers": [offer.model_dump(mode="json") for offer in offers]}  # a bad time raises before any call
    for offer in body["offers"]:
        if offer.get("half_compensation") is False:
            del offer["half_compensation"]
        if offer.get("hotel") is None:
            offer.pop("hotel", None)
    if explanation is not None:
        body["explanation"] = explanation
    headers = {"X-Internal-Key": key, "X-Request-ID": request_id}
    try:
        response = client.post(f"/internal/cases/{case_id}/offers", json=body, headers=headers)
    except httpx2.HTTPError as exc:
        # "from None": the chained error can carry the URL and the key.
        raise TripsError(f"trips-service did not answer ({type(exc).__name__})") from None
    if response.status_code not in (200, 201):
        raise TripsError(f"trips-service answered status {response.status_code}")
    try:
        return TripsAnswer.model_validate_json(response.content)
    except ValidationError as exc:
        raise TripsError("trips-service answer is not valid: " + _paths(exc)) from None
