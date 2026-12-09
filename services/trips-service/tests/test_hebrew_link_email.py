"""PR 19, slice 4 (Task 7): every email that has the offer link gets one Hebrew line after it.

The line is "עברית (Hebrew): " followed by the same link with ?lang=he. The English text stays exact, emails without
a link get no line, and the stored text is the text that is sent. Real Postgres, no network, no model.
"""

import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx2
import pytest
from fastapi.testclient import TestClient

from app import email
from app.agent import get_agent_client
from app.config import get_settings
from app.internal import get_now
from app.main import app
from app.messages import notification_text, with_hebrew_link
from app.offers import AlternativeOffer, RefundOffer, store_offers
from app.timers import run_timers
from app.webhooks import get_db
from tests.helpers import FakeAgent, add_case, add_offered_case, new_connection

UTC = timezone.utc
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
NEW_TIME = datetime(2026, 12, 8, 19, 0, tzinfo=UTC)  # 21:00 in Israel
BASE = "http://127.0.0.1:8000"
LABEL = "עברית (Hebrew): "
HEBREW_LETTERS = re.compile("[֐-׿]")
ADDRESS = "traveler-test@example.invalid"


def alt(flight_number="6H563", hold_id=12) -> AlternativeOffer:
    return AlternativeOffer(
        kind="ALTERNATIVE",
        flight_number=flight_number,
        direction="D",
        airport_code="ATH",
        scheduled_time=NOW + timedelta(hours=3),
        hold_id=hold_id,
        compensation_amount=Decimal("0.00"),
        expires_at=NOW + timedelta(hours=2),
    )


def refund() -> RefundOffer:
    return RefundOffer(kind="REFUND", refund_amount=Decimal("1840.00"), compensation_amount=Decimal("3060.00"))


def bodies(db, case_id):
    rows = db.execute("SELECT body FROM notification WHERE case_id = %s ORDER BY id", (case_id,)).fetchall()
    db.rollback()
    return [row[0] for row in rows]


def hebrew_lines(body):
    return [line for line in body.split("\n") if line.startswith(LABEL)]


def check_link_block(body, token, english_start):
    """One English link line, then exactly one Hebrew line with the same token and ?lang=he, right after it."""
    lines = body.split("\n")
    link = f"{BASE}/offers/{token}"
    index = next(i for i, line in enumerate(lines) if line.startswith(english_start))
    assert lines[index] == f"{english_start}{link}"
    assert lines[index + 1] == f"{LABEL}{link}?lang=he"
    assert hebrew_lines(body) == [lines[index + 1]]
    assert body.count(token) == 2  # the English link and the Hebrew link, and nowhere else


def suppliers_client():
    # The timers release holds at the supplier. This fake answers every release with 200.
    return httpx2.Client(
        base_url="http://127.0.0.1:9",
        transport=httpx2.MockTransport(lambda request: httpx2.Response(200, json={"released": 0})),
    )


@pytest.fixture
def api(db, database_url, test_schema):
    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_now] = lambda: NOW
    yield TestClient(app)
    app.dependency_overrides.clear()


# ---------- the helper itself ----------


def test_the_line_comes_right_after_the_link_line():
    link = f"{BASE}/offers/abc"
    text = f"Your flight was cancelled.\nChoose here: {link}"

    assert with_hebrew_link(text, link) == f"Your flight was cancelled.\nChoose here: {link}\n{LABEL}{link}?lang=he"


def test_no_link_or_a_link_not_in_the_text_gives_the_text_back_unchanged():
    text = "Your flight was cancelled.\nWe could not prepare an offer for you."

    assert with_hebrew_link(text, None) == text
    assert with_hebrew_link(text, f"{BASE}/offers/abc") == text


def test_removing_the_hebrew_line_gives_the_english_text_back_exactly():
    link = f"{BASE}/offers/abc"
    text = f"Line one.\nChoose here: {link}\n\nLast line."

    with_line = with_hebrew_link(text, link)

    assert with_line.split("\n") == [
        "Line one.",
        f"Choose here: {link}",
        f"{LABEL}{link}?lang=he",
        "",
        "Last line.",
    ]
    assert "\n".join(line for line in with_line.split("\n") if not line.startswith(LABEL)) == text


# ---------- every email type with the link ----------


def test_a_cancellation_offer_has_one_hebrew_line_and_the_english_text_is_unchanged(db):
    case_id = add_case(db)
    alternatives = [alt("6H563", 12), alt("6H565", 13)]

    store_offers(db, case_id, [*alternatives, refund()], NOW, BASE)

    [body] = bodies(db, case_id)
    token = db.execute("SELECT token FROM case_ WHERE id = %s", (case_id,)).fetchone()[0]
    db.rollback()
    check_link_block(body, token, "Choose here: ")
    expected = notification_text(alternatives, refund(), f"{BASE}/offers/{token}")
    assert body == expected + f"\n{LABEL}{BASE}/offers/{token}?lang=he"


def test_a_refund_only_offer_has_one_hebrew_line(db):
    case_id = add_case(db)

    store_offers(db, case_id, [refund()], NOW, BASE)

    [body] = bodies(db, case_id)
    token = db.execute("SELECT token FROM case_ WHERE id = %s", (case_id,)).fetchone()[0]
    db.rollback()
    check_link_block(body, token, "You can choose the refund here: ")


def test_a_delay_offer_has_one_hebrew_line(db):
    case_id = add_case(db)
    db.execute(
        "UPDATE disruption SET type = 'DELAY_5H', new_time = %s "
        "WHERE id = (SELECT disruption_id FROM case_ WHERE id = %s)",
        (NEW_TIME, case_id),
    )
    db.commit()

    store_offers(db, case_id, [alt("6H563", 12), refund()], NOW, BASE)

    [body] = bodies(db, case_id)
    token = db.execute("SELECT token FROM case_ WHERE id = %s", (case_id,)).fetchone()[0]
    db.rollback()
    check_link_block(body, token, "Choose here: ")


def test_an_expired_offer_has_one_hebrew_line(db):
    case = add_offered_case(
        db,
        alternatives=(
            {"flight_number": "6H900", "scheduled_time": NOW + timedelta(days=3), "expires_at": NOW - timedelta(hours=1),
             "compensation": "0.00", "hold_id": "11"},
        ),
        refund=("920.00", "0.00"),
        token_expires_at=NOW + timedelta(days=14),
    )

    run_timers(db, suppliers_client(), NOW, BASE)

    [body] = bodies(db, case.case_id)
    check_link_block(body, case.token, "You can still choose the refund here: ")


def test_an_expired_delay_offer_has_one_hebrew_line(db):
    case = add_offered_case(
        db,
        alternatives=(
            {"flight_number": "6H900", "scheduled_time": NOW + timedelta(days=3), "expires_at": NOW - timedelta(hours=1),
             "compensation": "0.00", "hold_id": "11"},
        ),
        refund=("920.00", "0.00"),
        token_expires_at=NEW_TIME,
    )
    db.execute(
        "UPDATE disruption SET type = 'DELAY_5H', new_time = %s "
        "WHERE id = (SELECT disruption_id FROM case_ WHERE id = %s)",
        (NEW_TIME, case.case_id),
    )
    db.execute(
        "UPDATE segment SET status = 'time_changed' WHERE booking_id = (SELECT booking_id FROM case_ WHERE id = %s)",
        (case.case_id,),
    )
    db.commit()

    run_timers(db, suppliers_client(), NOW, BASE)

    [body] = bodies(db, case.case_id)
    check_link_block(body, case.token, "If you prefer a refund, you can choose it until then: ")


def choose_that_fails(api, case, lang_query=""):
    app.dependency_overrides[get_agent_client] = lambda: FakeAgent(lambda request: httpx2.Response(409, json={})).client
    response = api.post(f"/offers/{case.token}/choose{lang_query}", data={"offer_id": str(case.offer_ids[0])},
                        follow_redirects=False)
    assert response.status_code == 303


def failed_choice_case(db):
    alternatives = (
        {"flight_number": "6H900", "scheduled_time": NOW + timedelta(days=3), "expires_at": NOW + timedelta(hours=20),
         "compensation": "0.00", "hold_id": "11"},
    )
    return add_offered_case(db, alternatives=alternatives, refund=("920.00", "0.00"),
                            token_expires_at=NOW + timedelta(days=14))


def test_a_failed_choice_has_one_hebrew_line(db, api):
    case = failed_choice_case(db)

    choose_that_fails(api, case)

    [body] = bodies(db, case.case_id)
    check_link_block(body, case.token, "You can still choose the refund here: ")


def test_a_failed_choice_of_a_delayed_flight_has_one_hebrew_line(db, api):
    case = failed_choice_case(db)
    db.execute(
        "UPDATE disruption SET type = 'DELAY_5H', new_time = %s "
        "WHERE id = (SELECT disruption_id FROM case_ WHERE id = %s)",
        (NEW_TIME, case.case_id),
    )
    db.execute(
        "UPDATE segment SET status = 'time_changed' WHERE booking_id = (SELECT booking_id FROM case_ WHERE id = %s)",
        (case.case_id,),
    )
    db.execute("UPDATE case_ SET token_expires_at = %s WHERE id = %s", (NEW_TIME, case.case_id))
    db.commit()

    choose_that_fails(api, case)

    [body] = bodies(db, case.case_id)
    check_link_block(body, case.token, "If you prefer a refund, you can choose it until then: ")


# ---------- emails without a link get no line ----------


def test_an_email_with_no_offers_has_no_hebrew_line(db):
    case_id = add_case(db)

    store_offers(db, case_id, [], NOW, BASE)

    [body] = bodies(db, case_id)
    assert "We could not prepare an offer for you." in body
    assert LABEL not in body and "lang=he" not in body


def test_an_expired_offer_without_a_refund_has_no_hebrew_line(db):
    case = add_offered_case(
        db,
        alternatives=(
            {"flight_number": "6H900", "scheduled_time": NOW + timedelta(days=3), "expires_at": NOW - timedelta(hours=1),
             "compensation": "0.00", "hold_id": "11"},
        ),
    )

    run_timers(db, suppliers_client(), NOW, BASE)

    [body] = bodies(db, case.case_id)
    assert "no longer held" in body and "representative" in body
    assert LABEL not in body and "lang=he" not in body and case.token not in body


# ---------- the stored text is the sent text, and the Hebrew link opens the Hebrew page ----------


class FakeSes:
    """Stands for the SES client: it keeps the body of each email it is asked to send."""

    def __init__(self):
        self.bodies = []

    def send_email(self, **kwargs):
        self.bodies.append(kwargs["Content"]["Simple"]["Body"]["Text"]["Data"])


def test_the_sent_text_is_the_stored_text_with_the_hebrew_line(db):
    case_id = add_case(db)
    db.execute("UPDATE booking SET traveler_email = %s WHERE id = (SELECT booking_id FROM case_ WHERE id = %s)",
               (ADDRESS, case_id))
    db.commit()
    store_offers(db, case_id, [alt("6H563", 12), refund()], NOW, BASE)
    [stored] = bodies(db, case_id)
    ses = FakeSes()
    settings = get_settings().model_copy(update={"email_mode": "ses", "ses_verified_to": ADDRESS})

    email.deliver_pending(db, ses, settings)

    assert ses.bodies == [stored]
    assert len(hebrew_lines(stored)) == 1


def test_the_hebrew_link_opens_the_hebrew_page(db, api):
    case = failed_choice_case(db)
    choose_that_fails(api, case)
    [body] = bodies(db, case.case_id)
    [hebrew] = hebrew_lines(body)
    link = hebrew[len(LABEL):]

    assert link == f"{BASE}/offers/{case.token}?lang=he"
    page = api.get(link.replace(BASE, ""))

    assert page.status_code == 200
    assert HEBREW_LETTERS.search(page.text)
