"""The client of suppliers-sim: asks for the seat blocks near a flight.

One function asks, nothing else. A failure raises SupplierError, and the message of that error has
only a status code, an error class name or field paths: never the URL and never the answer body.
There is no retry here and nothing is logged here: the job fails, its message stays on the queue,
and the queue delivers it again (see consumer.py).
"""

import logging
from datetime import datetime, timedelta
from typing import Literal

import httpx2
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from app.config import Settings
from app.jobs import UtcDateTime

# The HTTP library logs every request at INFO, WITH the full URL and query. No URL may reach a log
# (decision of the user, 4.4), so its loggers only speak from WARNING up.
for _noisy in ("httpx2", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

CONNECT_TIMEOUT_S = 2  # a stopped suppliers-sim fails in seconds
READ_TIMEOUT_S = 5


class SupplierError(Exception):
    """suppliers-sim did not give a valid answer."""


class SeatBlock(BaseModel):
    """One block of Issta seats on one flight: the answer of suppliers-sim (its SeatBlockOut)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    flight_number: str
    direction: Literal["D", "A"]
    airport_code: str
    scheduled_time: UtcDateTime
    total: int
    sold: int
    held: int
    free: int  # 0 for a cancelled flight
    cancelled: bool


_BLOCKS = TypeAdapter(list[SeatBlock])


def get_suppliers_client(settings: Settings) -> httpx2.Client:
    # No network call happens here. Redirects are not followed: a 3xx is an error.
    return httpx2.Client(
        base_url=settings.suppliers_url,
        timeout=httpx2.Timeout(connect=CONNECT_TIMEOUT_S, read=READ_TIMEOUT_S, write=READ_TIMEOUT_S, pool=CONNECT_TIMEOUT_S),
        follow_redirects=False,
    )


def _utc_text(value: datetime) -> str:
    if value.utcoffset() != timedelta(0):
        raise ValueError("the time must be a UTC datetime")
    return value.isoformat().replace("+00:00", "Z")


def _paths(exc: ValidationError) -> str:
    # exc.errors() holds the input values, so only the field paths and error types are used.
    problems = []
    for err in exc.errors():
        path = ".".join(str(part) for part in err["loc"]) or "(body)"
        problems.append(f"{path}: {err['type']}")
    return "; ".join(problems)


def search_seat_blocks(
    client: httpx2.Client, airport_code: str, direction: str, from_time: datetime, to_time: datetime
) -> list[SeatBlock]:
    """The blocks of one airport and direction with from_time <= scheduled_time <= to_time (both inclusive)."""
    params = {
        "airport_code": airport_code,
        "direction": direction,
        "from": _utc_text(from_time),
        "to": _utc_text(to_time),
    }
    try:
        response = client.get("/seat-blocks/search", params=params)
    except httpx2.HTTPError as exc:
        # "from None": the chained error can carry the URL.
        raise SupplierError(f"suppliers-sim did not answer ({type(exc).__name__})") from None
    if response.status_code != 200:
        raise SupplierError(f"suppliers-sim answered status {response.status_code}")
    try:
        return _BLOCKS.validate_json(response.content)
    except ValidationError as exc:
        raise SupplierError("suppliers-sim answer is not valid: " + _paths(exc)) from None


def get_seat_block(client: httpx2.Client, flight_number: str, direction: str, scheduled_time: datetime) -> SeatBlock | None:
    """One block by its flight, also a private one (the search never shows those). None when there is none."""
    params = {"flight_number": flight_number, "direction": direction, "scheduled_time": _utc_text(scheduled_time)}
    try:
        response = client.get("/seat-blocks", params=params)
    except httpx2.HTTPError as exc:
        raise SupplierError(f"suppliers-sim did not answer ({type(exc).__name__})") from None
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise SupplierError(f"suppliers-sim answered status {response.status_code}")
    try:
        return SeatBlock.model_validate_json(response.content)
    except ValidationError as exc:
        raise SupplierError("suppliers-sim answer is not valid: " + _paths(exc)) from None


class Hold(BaseModel):
    """One seat hold: the answer of suppliers-sim (its HoldOut)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: int
    case_id: str
    flight_number: str
    direction: Literal["D", "A"]
    scheduled_time: UtcDateTime
    passengers: int
    status: str
    created_at: UtcDateTime
    expires_at: UtcDateTime


def hold_seats(client: httpx2.Client, case_id: str, block: SeatBlock, passengers: int, expires_at: datetime) -> Hold | None:
    """Hold seats for one case on one flight. Returns the Hold (201 new, 200 same case and flight again),
    or None for 409 (not enough free seats, or the flight is cancelled) and for a hold that was RELEASED.
    Anything else raises SupplierError.
    """
    body = {
        "case_id": case_id,
        "flight_number": block.flight_number,
        "direction": block.direction,
        "scheduled_time": _utc_text(block.scheduled_time),
        "passengers": passengers,
        "expires_at": _utc_text(expires_at),  # a time that is not UTC raises ValueError before any call
    }
    try:
        response = client.post("/seat-holds", json=body)
    except httpx2.HTTPError as exc:
        raise SupplierError(f"suppliers-sim did not answer ({type(exc).__name__})") from None
    if response.status_code == 409:
        return None  # the body is not read
    if response.status_code not in (200, 201):
        raise SupplierError(f"suppliers-sim answered status {response.status_code}")
    try:
        hold = Hold.model_validate_json(response.content)
    except ValidationError as exc:
        raise SupplierError("suppliers-sim answer is not valid: " + _paths(exc)) from None
    # If a hold was released (it expired) and the same case and flight ask again, suppliers-sim returns the old
    # RELEASED hold with 200 and does NOT hold the seats again. Using it would be an offer with no seats behind
    # it, so it is treated like a conflict: the caller takes the next flight.
    if hold.status == "RELEASED":
        return None
    # Only the word "HELD" is checked, the status text itself is not put in the error.
    if hold.status != "HELD":
        raise SupplierError("suppliers-sim answered a hold that is not HELD")
    return hold


class HoldConflict(SupplierError):
    """suppliers-sim answered 409 to a confirm or a release (the hold is already in the other final state)."""


def _finish_hold(client: httpx2.Client, hold_id: int, case_id: str, action: str, wanted: str, request_id: str) -> Hold:
    try:
        response = client.post(f"/seat-holds/{hold_id}/{action}", headers={"X-Request-ID": request_id})
    except httpx2.HTTPError as exc:
        raise SupplierError(f"suppliers-sim did not answer ({type(exc).__name__})") from None
    if response.status_code == 409:
        raise HoldConflict("suppliers-sim answered status 409")  # the body is not read
    if response.status_code != 200:
        raise SupplierError(f"suppliers-sim answered status {response.status_code}")
    try:
        hold = Hold.model_validate_json(response.content)
    except ValidationError as exc:
        raise SupplierError("suppliers-sim answer is not valid: " + _paths(exc)) from None
    # Only the word is checked: neither the status text nor the ids are put in the error.
    if hold.status != wanted:
        raise SupplierError(f"suppliers-sim answered a hold that is not {wanted}")
    # The call has already changed the hold, so this check can only report a wrong id, not prevent it.
    if hold.id != hold_id or hold.case_id != case_id:
        raise SupplierError("suppliers-sim answered a hold that is not the one asked for")
    return hold


def confirm_hold(client: httpx2.Client, hold_id: int, case_id: str, request_id: str) -> Hold:
    """The traveler chose this hold: its seats become sold. 200 again for a hold that is already CONFIRMED."""
    return _finish_hold(client, hold_id, case_id, "confirm", "CONFIRMED", request_id)


def release_hold(client: httpx2.Client, hold_id: int, case_id: str, request_id: str) -> Hold:
    """The hold is not needed: its seats are free again. 200 again for a hold that is already RELEASED."""
    return _finish_hold(client, hold_id, case_id, "release", "RELEASED", request_id)


def set_reservation(client: httpx2.Client, booking_id: int, state: dict, request_id: str) -> None:
    """Set the hotel reservation of a booking to this state. The same state again changes nothing."""
    try:
        response = client.put(f"/hotel-reservations/{booking_id}", json=state, headers={"X-Request-ID": request_id})
    except httpx2.HTTPError as exc:
        raise SupplierError(f"suppliers-sim did not answer ({type(exc).__name__})") from None
    if response.status_code != 200:
        raise SupplierError(f"suppliers-sim answered status {response.status_code}")
