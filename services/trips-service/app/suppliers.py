"""The one call trips-service makes to suppliers-sim while it serves a request: block a flight's seats."""

from datetime import datetime
from functools import lru_cache

import httpx2

from app.config import get_settings

CONNECT_TIMEOUT_S = 2
READ_TIMEOUT_S = 5
BLOCK_ANSWERS = ("cancelled", "no_block")


class BlockCancelError(Exception):
    """suppliers-sim did not confirm. The message never has a URL or an answer body."""


@lru_cache
def get_suppliers_client() -> httpx2.Client:
    # One client per process. No network call happens here. Tests replace this dependency.
    return httpx2.Client(
        base_url=get_settings().suppliers_url,
        timeout=httpx2.Timeout(READ_TIMEOUT_S, connect=CONNECT_TIMEOUT_S),
        follow_redirects=False,
    )


def cancel_block(client: httpx2.Client, flight_number: str, direction: str, scheduled_time: datetime) -> None:
    """Mark the seat block of a flight cancelled. Safe to repeat. Raises BlockCancelError."""
    body = {
        "flight_number": flight_number,
        "direction": direction,
        "scheduled_time": scheduled_time.isoformat().replace("+00:00", "Z"),
    }
    try:
        response = client.post("/seat-blocks/cancel", json=body)
    except httpx2.HTTPError as exc:
        raise BlockCancelError(f"no answer ({type(exc).__name__})") from None
    if response.status_code != 200:
        raise BlockCancelError(f"status {response.status_code}")
    try:
        answer = response.json()["status"]
    except (ValueError, KeyError, TypeError):
        answer = None
    if answer not in BLOCK_ANSWERS:
        raise BlockCancelError("an answer we do not understand")
