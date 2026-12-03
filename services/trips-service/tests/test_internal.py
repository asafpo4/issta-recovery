"""Tests for POST /internal/cases/{case_id}/offers.

The 401 tests need no database: the key is checked before the connection is opened.
Every other test uses the `api` fixture, which points the route at the temporary test schema.
"""

import logging
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.internal import get_now
from app.main import app
from app.webhooks import get_db
from tests.helpers import add_case, count_rows, new_connection

KEY = "test-internal-key-0123456789"  # the same value as tests/conftest.py
WRONG_KEY = "test-internal-key-0123456780"
NOW = datetime(2026, 12, 3, 5, 0, tzinfo=timezone.utc)
ERROR_KEYS = {"code", "message", "details", "request_id"}


def path(case_id) -> str:
    return f"/internal/cases/{case_id}/offers"


def alt_json(**changes) -> dict:
    body = {
        "kind": "ALTERNATIVE",
        "flight_number": "6H563",
        "direction": "D",
        "airport_code": "ATH",
        "scheduled_time": "2026-12-03T10:00:00Z",
        "hold_id": 12,
        "compensation_amount": "0.00",
        "expires_at": "2026-12-03T07:00:00Z",
    }
    body.update(changes)
    return body


def refund_json(**changes) -> dict:
    body = {"kind": "REFUND", "refund_amount": "1840.00", "compensation_amount": "3060.00"}
    body.update(changes)
    return body


@pytest.fixture
def anonymous():
    return TestClient(app)


@pytest.fixture
def api(db, database_url, test_schema):
    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_now] = lambda: NOW
    yield TestClient(app, headers={"X-Internal-Key": KEY})
    app.dependency_overrides.clear()


def test_no_key_is_401(anonymous):
    response = anonymous.post(path(1), json={"offers": []})

    assert response.status_code == 401
    assert set(response.json()["error"]) == ERROR_KEYS
    assert response.json()["error"]["code"] == "unauthorized"


def test_wrong_key_is_401(anonymous):
    response = anonymous.post(path(1), json={"offers": []}, headers={"X-Internal-Key": WRONG_KEY})

    assert response.status_code == 401


def test_the_webhook_key_does_not_open_the_internal_endpoint(anonymous):
    response = anonymous.post(path(1), json={"offers": []}, headers={"X-Internal-Key": "test-webhook-key-0123456789"})

    assert response.status_code == 401


def test_unknown_case_is_404(api):
    response = api.post(path(999999), json={"offers": []})

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_new_offers_are_201_and_the_answer_has_no_token(api, db):
    case_id = add_case(db)

    response = api.post(path(case_id), json={"offers": [alt_json(), refund_json()]})

    assert response.status_code == 201
    assert response.json() == {"status": "stored", "case_status": "OFFERED"}
    token = db.execute("SELECT token FROM case_ WHERE id = %s", (case_id,)).fetchone()[0]
    assert token and token not in response.text


def test_refund_only_is_201_contact(api, db):
    case_id = add_case(db)

    response = api.post(path(case_id), json={"offers": [refund_json()]})

    assert (response.status_code, response.json()["case_status"]) == (201, "CONTACT")


def test_empty_list_is_201_contact(api, db):
    case_id = add_case(db)

    response = api.post(path(case_id), json={"offers": []})

    assert (response.status_code, response.json()["case_status"]) == (201, "CONTACT")


def test_the_second_post_is_200_duplicate_and_changes_nothing(api, db):
    case_id = add_case(db)
    api.post(path(case_id), json={"offers": [alt_json(), refund_json()]})
    before = (count_rows(db, "offer"), count_rows(db, "notification"), count_rows(db, "flight"))

    again = api.post(path(case_id), json={"offers": [alt_json(), refund_json()]})

    assert (again.status_code, again.json()) == (200, {"status": "duplicate"})
    assert (count_rows(db, "offer"), count_rows(db, "notification"), count_rows(db, "flight")) == before


def test_offers_for_a_contact_case_from_the_start_are_409(api, db):
    case_id = add_case(db, status="CONTACT")

    response = api.post(path(case_id), json={"offers": [refund_json()]})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"
    assert count_rows(db, "offer") == 0


def test_an_alternative_that_is_already_expired_is_422_and_writes_nothing(api, db):
    case_id = add_case(db)

    response = api.post(path(case_id), json={"offers": [alt_json(expires_at="2026-12-03T05:00:00Z")]})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert count_rows(db, "offer") == 0 and count_rows(db, "notification") == 0


BAD_BODIES = {
    "no offers key": {},
    "unknown field at the top": {"offers": [], "extra": 1},
    "unknown field in an offer": {"offers": [alt_json(extra=1)]},
    "unknown kind": {"offers": [alt_json(kind="HOTEL")]},
    "money as a JSON number": {"offers": [refund_json(refund_amount=1840.0)]},
    "money as an integer": {"offers": [refund_json(refund_amount=1840)]},
    "money with 3 decimals": {"offers": [refund_json(refund_amount="1840.001")]},
    "negative money": {"offers": [refund_json(refund_amount="-1.00")]},
    "money too large": {"offers": [refund_json(refund_amount="100000000.00")]},
    "money not a number": {"offers": [refund_json(refund_amount="NaN")]},
    "time with no offset": {"offers": [alt_json(scheduled_time="2026-12-03T10:00:00")]},
    "time not in UTC": {"offers": [alt_json(scheduled_time="2026-12-03T12:00:00+02:00")]},
    "expiry with no offset": {"offers": [alt_json(expires_at="2026-12-03T07:00:00")]},
    "hold id as text": {"offers": [alt_json(hold_id="12")]},
    "hold id zero": {"offers": [alt_json(hold_id=0)]},
    "bad direction": {"offers": [alt_json(direction="X")]},
    "empty flight number": {"offers": [alt_json(flight_number="")]},
    "three alternatives": {"offers": [alt_json(flight_number=n, hold_id=i + 1) for i, n in enumerate(["6H1", "6H2", "6H3"])]},
    "the same flight twice": {"offers": [alt_json(hold_id=1), alt_json(hold_id=2)]},
    "two refunds": {"offers": [refund_json(), refund_json()]},
    "a refund with an expiry": {"offers": [refund_json(expires_at="2026-12-03T07:00:00Z")]},
}


@pytest.mark.parametrize("body", BAD_BODIES.values(), ids=BAD_BODIES.keys())
def test_a_bad_body_is_422_and_writes_nothing(api, db, body):
    case_id = add_case(db)

    response = api.post(path(case_id), json=body)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert count_rows(db, "offer") == 0 and count_rows(db, "notification") == 0
    assert db.execute("SELECT status FROM case_ WHERE id = %s", (case_id,)).fetchone()[0] == "OPEN"


def test_the_key_and_the_token_are_never_logged(api, db, caplog):
    case_id = add_case(db)
    caplog.set_level(logging.DEBUG)

    api.post(path(case_id), json={"offers": [alt_json(), refund_json()]})
    api.post(path(case_id), json={"offers": [alt_json(), refund_json()]})
    api.post(path(case_id), json={"offers": []}, headers={"X-Internal-Key": WRONG_KEY})

    token = db.execute("SELECT token FROM case_ WHERE id = %s", (case_id,)).fetchone()[0]
    assert KEY not in caplog.text and WRONG_KEY not in caplog.text and token not in caplog.text
