"""PR 10.1: POST /seat-holds/expire frees the holds whose time ended."""

import pytest

from app.config import get_settings
from helpers import block, get_block, hold_body

BEFORE = "2000-01-01T00:00:00Z"
AFTER = "2099-06-01T00:00:00Z"


@pytest.fixture
def flight(client):
    client.put("/seat-blocks", json={"blocks": [block(total=20, sold=7)]})
    return client


def hold(client, case_id, expires_at="2099-01-01T00:00:00Z", passengers=2):
    body = hold_body(passengers, case_id, expires_at=expires_at)
    return client.post("/seat-holds", json=body).json()["id"]


def expire(client, **body):
    response = client.post("/seat-holds/expire", json={"keep_hold_ids": [], **body})
    assert response.status_code == 200
    return response.json()["released"]


def held(client):
    return get_block(client).json()["held"]


def test_only_expired_holds_are_released_and_a_repeat_changes_nothing(flight):
    hold(flight, "case-1", expires_at=BEFORE)
    hold(flight, "case-2")

    assert expire(flight) == 1
    assert held(flight) == 2
    assert expire(flight) == 0
    assert held(flight) == 2


def test_a_kept_hold_is_never_released(flight):
    kept = hold(flight, "case-1", expires_at=BEFORE)
    hold(flight, "case-2", expires_at=BEFORE, passengers=3)

    assert expire(flight, keep_hold_ids=[kept]) == 1
    assert held(flight) == 2
    assert flight.post(f"/seat-holds/{kept}/confirm").status_code == 200


def test_the_caller_clock_is_used_under_local(flight):
    hold(flight, "case-1")

    assert expire(flight, now=AFTER) == 1
    assert held(flight) == 0


def test_the_caller_clock_is_ignored_outside_local(flight, monkeypatch):
    hold(flight, "case-1")
    monkeypatch.setenv("APP_ENV", "aws")
    get_settings.cache_clear()

    assert expire(flight, now=AFTER) == 0
    assert held(flight) == 2
