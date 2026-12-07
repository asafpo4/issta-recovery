"""A delay of 8h or more, from the offers to the choice: the wording, the page, DONE, and a later cancellation."""

from datetime import timedelta

import httpx2
import pytest

from app.agent import get_agent_client
from app.internal import get_now
from app.main import app
from tests.helpers import FakeAgent
from tests.test_delay_8h import BEFORE, LATE, clock, tim, z  # noqa: F401
from tests.test_delays import (  # noqa: F401  (fixtures and helpers of the same world)
    SCHEDULED,
    airline,
    api,
    book,
    empty_queue_url_cache,
    sqs,
    suppliers,
)

INTERNAL = {"X-Internal-Key": "test-internal-key-0123456789"}
SENTENCE = "You can choose to fly on it."
EXPIRES = BEFORE + timedelta(hours=24)


def alternative(when, number="123", hold_id=1):
    return {
        "kind": "ALTERNATIVE", "flight_number": number, "direction": "D", "airport_code": "TLV",
        "scheduled_time": z(when), "hold_id": hold_id, "compensation_amount": "3060.00", "expires_at": z(EXPIRES),
    }


REFUND = {"kind": "REFUND", "refund_amount": "1840.00", "compensation_amount": "3060.00"}


def offer(api, db, *alternatives, report=True):
    app.dependency_overrides[get_now] = lambda: BEFORE
    book(db)
    tim(api, 540)
    response = api.post("/internal/cases/1/offers", json={"offers": [*alternatives, REFUND]}, headers=INTERNAL)
    assert response.status_code == 201
    db.commit()
    return db.execute("SELECT token FROM case_").fetchone()[0]


def email(db):
    db.commit()
    return [body for (body,) in db.execute("SELECT body FROM notification ORDER BY id").fetchall()]


def choose(api, db, token):
    offer_id = db.execute("SELECT id FROM offer WHERE kind = 'ALTERNATIVE' ORDER BY id DESC").fetchone()[0]
    return api.post(f"/offers/{token}/choose", data={"offer_id": offer_id}, follow_redirects=False)


def test_the_email_and_the_page_say_delayed_and_that_it_can_be_chosen(api, db, clock):
    token = offer(api, db, alternative(SCHEDULED + timedelta(hours=1), number="555", hold_id=2), alternative(LATE))

    body, page = email(db)[0], api.get(f"/offers/{token}").text

    for text in (body, page):
        assert "delayed by 9h" in text
        assert "counts as a cancellation" in text
        assert SENTENCE in text
        assert "your own flight, at its new time" in text.lower()
    assert body.count("your own flight") == 1
    assert "Your flight was cancelled." not in body


def test_without_the_delayed_flight_among_the_offers_the_wording_is_todays(api, db, clock):
    token = offer(api, db, alternative(SCHEDULED + timedelta(hours=1), number="555"))

    body, page = email(db)[0], api.get(f"/offers/{token}").text

    assert body.startswith("Your flight was cancelled.")
    assert "Your flight was cancelled" in page
    assert SENTENCE not in body + page


def test_choosing_the_delayed_flight_ends_in_done_on_that_flight(api, db, clock):
    agent = FakeAgent()
    app.dependency_overrides[get_agent_client] = lambda: agent.client
    token = offer(api, db, alternative(LATE))

    assert choose(api, db, token).status_code == 303

    db.commit()
    assert db.execute("SELECT status FROM case_").fetchone()[0] == "DONE"
    row = db.execute("SELECT f.scheduled_time, s.status FROM segment s JOIN flight f ON f.id = s.flight_id").fetchone()
    assert row == (LATE, "confirmed")
    assert "Your choice is confirmed." in email(db)[-1]


def test_choosing_it_after_a_real_cancellation_is_todays_failed_choice(api, db, clock):
    agent = FakeAgent(lambda request: httpx2.Response(409, json={"error": {"code": "conflict", "message": "x"}}))
    app.dependency_overrides[get_agent_client] = lambda: agent.client
    token = offer(api, db, alternative(LATE))
    airline(api)

    choose(api, db, token)

    db.commit()
    assert db.execute("SELECT status, chosen_offer_id FROM case_").fetchone() == ("CONTACT", None)
    assert "We could not complete your choice" in email(db)[-1]
    assert "You can still choose the refund here" in email(db)[-1]
    page = api.get(f"/offers/{token}").text
    assert SENTENCE not in page
