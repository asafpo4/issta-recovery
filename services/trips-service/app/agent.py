"""The client of agent-service: asks it to run the traveler's choice (confirm one hold, release the others).

One function calls, nothing else. A failure raises AgentError, and the message of that error has only a
status code or an error class name: never the URL, the answer body or the key. There is no retry here:
choice.py decides what a failure means, and the timer retries.
"""

import logging
from functools import lru_cache

import httpx2

from app.config import get_settings

# The HTTP library logs every request at INFO, WITH the full URL. No URL may reach a log.
for _noisy in ("httpx2", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

CONNECT_TIMEOUT_S = 2  # a stopped agent-service fails in seconds
WRITE_TIMEOUT_S = 5
# agent-service makes up to 4 supplier calls (confirm, release, release, hotel) of up to 5 s each, so the read
# timeout must be longer than 20 s. 25 s leaves room for the agent's own work.
AGENT_READ_TIMEOUT_S = 25


class AgentError(Exception):
    """agent-service did not finish the choice."""

    def __init__(self, message: str, confirmed: int | None = None, hotel_done: bool = False):
        super().__init__(message)
        self.confirmed = confirmed  # the hold that WAS confirmed, when a later step failed
        self.hotel_done = hotel_done  # True only when the agent says it got past the hotel step


class AgentConflict(AgentError):
    """409: the hold to confirm is lost. Trying again cannot work."""


def _confirmed(response: httpx2.Response) -> int | None:
    # Only this one number is taken from the error body.
    try:
        value = response.json()["error"]["details"]["confirmed"]
    except (ValueError, KeyError, TypeError):
        return None
    return value if type(value) is int else None


def _hotel_done(response: httpx2.Response) -> bool:
    # "failed_releases" is there only when the saga ran to its end; "hotel_failed" only when the hotel failed.
    try:
        details = response.json()["error"]["details"]
        return "failed_releases" in details and not details.get("hotel_failed")
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


@lru_cache
def get_agent_client() -> httpx2.Client:
    # One client per process. No network call happens here. Tests replace this dependency.
    return httpx2.Client(
        base_url=get_settings().agent_url,
        timeout=httpx2.Timeout(
            connect=CONNECT_TIMEOUT_S, read=AGENT_READ_TIMEOUT_S, write=WRITE_TIMEOUT_S, pool=CONNECT_TIMEOUT_S
        ),
        follow_redirects=False,  # a 3xx is an error
    )


def post_execute(
    client: httpx2.Client,
    key: str,
    case_id: int,
    confirm_hold_id: int | None,
    release_hold_ids: list[int],
    request_id: str,
    hotel: dict | None = None,
) -> None:
    """Ask agent-service to confirm one hold and release the others. Returns when it answered 200 "done"."""
    body = {"case_id": case_id, "confirm_hold_id": confirm_hold_id, "release_hold_ids": release_hold_ids}
    if hotel is not None:
        body["hotel"] = hotel
    try:
        response = client.post(
            "/internal/execute", json=body, headers={"X-Internal-Key": key, "X-Request-ID": request_id}
        )
    except httpx2.HTTPError as exc:
        # "from None": the chained error can carry the URL.
        raise AgentError(f"agent-service did not answer ({type(exc).__name__})") from None
    if response.status_code == 409:
        raise AgentConflict("agent-service answered status 409")
    if response.status_code != 200:
        confirmed = _confirmed(response) if response.status_code == 502 else None
        done = response.status_code == 502 and _hotel_done(response)
        raise AgentError(f"agent-service answered status {response.status_code}", confirmed, done)
    try:
        done = response.json().get("status") == "done"
    except (ValueError, AttributeError):  # not JSON, or JSON that is not an object
        done = False
    if not done:
        raise AgentError("agent-service answer is not valid")
