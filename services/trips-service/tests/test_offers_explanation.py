"""The explanation of a case (step 7.6): an optional text that agent-service sends with the offers.

It is stored in case_.explanation, shown on the offer page, and put in the one notification, between the facts and the link.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.db import init_schema
from app.internal import get_now
from app.main import app
from app.messages import notification_text
from app.offers import AlternativeOffer, OffersBody, RefundOffer, store_offers
from app.webhooks import get_db
from tests.helpers import add_case, new_connection

KEY = "test-internal-key-0123456789"  # the same value as tests/conftest.py
NOW = datetime(2026, 12, 3, 5, 0, tzinfo=timezone.utc)
BASE = "http://127.0.0.1:8000"
ERROR_KEYS = {"code", "message", "details", "request_id"}
EXPLANATION = "About your rights\nYou may choose a refund or a replacement flight (section 6(a)(2))."

REFUND = RefundOffer(kind="REFUND", refund_amount=Decimal("1840.00"), compensation_amount=Decimal("0.00"))
ALTERNATIVE = AlternativeOffer(
    kind="ALTERNATIVE", flight_number="6H563", direction="D", airport_code="ATH",
    scheduled_time=NOW + timedelta(hours=3), hold_id=12, compensation_amount=Decimal("0.00"),
    expires_at=NOW + timedelta(hours=2),
)


def body(explanation=None, offers=(REFUND,)) -> OffersBody:
    return OffersBody(offers=list(offers), explanation=explanation)


def stored_explanation(conn, case_id):
    return conn.execute("SELECT explanation FROM case_ WHERE id = %s", (case_id,)).fetchone()[0]


def notification_body(conn, case_id) -> str:
    return conn.execute("SELECT body FROM notification WHERE case_id = %s", (case_id,)).fetchone()[0]


# ---------------------------------------------------------------- the body model
def test_the_field_is_optional_and_none_by_default():
    assert OffersBody(offers=[REFUND]).explanation is None


def test_a_good_explanation_is_accepted_with_a_newline():
    assert body(EXPLANATION).explanation == EXPLANATION


def test_1500_characters_are_accepted_and_1501_are_refused():
    assert body("a" * 1500).explanation == "a" * 1500
    with pytest.raises(ValidationError):
        body("a" * 1501)


@pytest.mark.parametrize("text", [
    "a < b", "a > b", "<script>alert(1)</script>",  # markup
    "bell\x07here", "tab\there", "carriage\rreturn", "nul\x00here", "escape\x1bhere", "del\x7fhere",  # control characters
    "café", "שלום", "it’s",  # not ASCII
    "",  # nothing to show
])
def test_a_bad_explanation_is_refused(text):
    with pytest.raises(ValidationError):
        body(text)


def test_an_explanation_with_no_offers_is_refused():
    with pytest.raises(ValidationError):
        body(EXPLANATION, offers=())
    assert OffersBody(offers=[]).explanation is None  # no offers and no explanation is the contact case: still fine


# ---------------------------------------------------------------- the store
def test_the_explanation_is_stored_and_is_in_the_notification(db):
    case_id = add_case(db)

    store_offers(db, case_id, [ALTERNATIVE, REFUND], NOW, BASE, EXPLANATION)

    assert stored_explanation(db, case_id) == EXPLANATION
    text = notification_body(db, case_id)
    assert EXPLANATION in text
    assert text.index(EXPLANATION) < text.index("Choose here: ")


def test_without_an_explanation_the_column_is_null_and_the_notification_is_as_before(db):
    case_id = add_case(db)

    store_offers(db, case_id, [ALTERNATIVE, REFUND], NOW, BASE)

    assert stored_explanation(db, case_id) is None
    token = db.execute("SELECT token FROM case_ WHERE id = %s", (case_id,)).fetchone()[0]
    assert notification_body(db, case_id) == (
        notification_text([ALTERNATIVE], REFUND, f"{BASE}/offers/{token}")
        + f"\nעברית (Hebrew): {BASE}/offers/{token}?lang=he"
    )


def test_a_refund_only_case_stores_the_explanation_too(db):
    case_id = add_case(db)

    store_offers(db, case_id, [REFUND], NOW, BASE, EXPLANATION)

    assert stored_explanation(db, case_id) == EXPLANATION
    assert notification_body(db, case_id).index(EXPLANATION) < notification_body(db, case_id).index("You can choose the refund here")


def test_no_offers_stores_no_explanation(db):
    case_id = add_case(db, status="CONTACT")

    store_offers(db, case_id, [], NOW, BASE, EXPLANATION)  # the HTTP body refuses this; the store is safe too

    assert stored_explanation(db, case_id) is None
    assert EXPLANATION not in notification_body(db, case_id)


def test_a_duplicate_keeps_the_first_text(db):
    case_id = add_case(db)
    store_offers(db, case_id, [ALTERNATIVE, REFUND], NOW, BASE, EXPLANATION)

    again = store_offers(db, case_id, [ALTERNATIVE, REFUND], NOW, BASE, "About your rights\nA different text.")

    assert again.status == "duplicate"
    assert stored_explanation(db, case_id) == EXPLANATION
    assert notification_body(db, case_id).count("About your rights") == 1


# ---------------------------------------------------------------- the schema
def test_the_schema_adds_the_column_to_an_existing_table_and_can_run_twice(db, test_schema):
    db.execute("ALTER TABLE case_ DROP COLUMN explanation")  # like a database made before step 7.6
    db.commit()

    init_schema(db, test_schema)
    init_schema(db, test_schema)

    found = db.execute(
        "SELECT data_type FROM information_schema.columns "
        "WHERE table_schema = %s AND table_name = 'case_' AND column_name = 'explanation'",
        (test_schema,),
    ).fetchone()
    assert found == ("text",)


# ---------------------------------------------------------------- the endpoint
@pytest.fixture
def api(db, database_url, test_schema):
    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_now] = lambda: NOW
    yield TestClient(app, headers={"X-Internal-Key": KEY})
    app.dependency_overrides.clear()


def refund_json() -> dict:
    return {"kind": "REFUND", "refund_amount": "1840.00", "compensation_amount": "0.00"}


def test_the_endpoint_stores_the_explanation(api, db):
    case_id = add_case(db)

    response = api.post(f"/internal/cases/{case_id}/offers", json={"offers": [refund_json()], "explanation": EXPLANATION})

    assert response.status_code == 201
    assert stored_explanation(db, case_id) == EXPLANATION


@pytest.mark.parametrize("explanation", ["<script>", "a" * 1501, "café", "bell\x07"])
def test_the_endpoint_refuses_a_bad_explanation_with_the_error_shape(api, db, explanation):
    case_id = add_case(db)

    response = api.post(f"/internal/cases/{case_id}/offers", json={"offers": [refund_json()], "explanation": explanation})

    assert response.status_code == 422
    assert set(response.json()["error"]) == ERROR_KEYS and response.json()["error"]["code"] == "validation_error"
    assert stored_explanation(db, case_id) is None
    assert db.execute("SELECT count(*) FROM offer").fetchone()[0] == 0  # nothing was stored


def test_the_endpoint_refuses_an_explanation_with_no_offers(api, db):
    case_id = add_case(db)

    response = api.post(f"/internal/cases/{case_id}/offers", json={"offers": [], "explanation": EXPLANATION})

    assert response.status_code == 422 and response.json()["error"]["code"] == "validation_error"


def test_the_endpoint_still_accepts_a_body_without_the_field(api, db):
    case_id = add_case(db)

    response = api.post(f"/internal/cases/{case_id}/offers", json={"offers": [refund_json()]})

    assert response.status_code == 201 and stored_explanation(db, case_id) is None
