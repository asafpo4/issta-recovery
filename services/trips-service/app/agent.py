"""The client of agent-service: asks it to run the traveler's choice (confirm one hold, release the others).

One function calls, nothing else. A failure raises AgentError, and the message of that error has only a
status code or an error class name: never the URL, the answer body or the key. There is no retry here:
the case stays CHOSEN and the traveler presses the button again (see choice.py).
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
# agent-service makes up to 3 supplier calls (confirm, release, release) of up to 5 s each, so the read
# timeout must be longer than 15 s. 20 s leaves room for the agent's own work.
AGENT_READ_TIMEOUT_S = 20


class AgentError(Exception):
    """agent-service did not finish the choice."""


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
) -> None:
    """Ask agent-service to confirm one hold and release the others. Returns when it answered 200 "done"."""
    body = {"case_id": case_id, "confirm_hold_id": confirm_hold_id, "release_hold_ids": release_hold_ids}
    try:
        response = client.post(
            "/internal/execute", json=body, headers={"X-Internal-Key": key, "X-Request-ID": request_id}
        )
    except httpx2.HTTPError as exc:
        # "from None": the chained error can carry the URL.
        raise AgentError(f"agent-service did not answer ({type(exc).__name__})") from None
    if response.status_code != 200:
        raise AgentError(f"agent-service answered status {response.status_code}")
    try:
        done = response.json().get("status") == "done"
    except (ValueError, AttributeError):  # not JSON, or JSON that is not an object
        done = False
    if not done:
        raise AgentError("agent-service answer is not valid")
