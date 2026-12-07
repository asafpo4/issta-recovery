"""PR 10.1: the timers (OPEN over 10 minutes, expired offers, expired holds) and the page after them."""

import json
import threading
from datetime import datetime, timedelta, timezone

import httpx2
import pytest
from fastapi.testclient import TestClient

from app.internal import get_now
from app.main import app
from app.offers import RefundOffer, store_offers
from app.timers import run_timers
from app.webhooks import get_db
from tests.helpers import add_case, add_offered_case, new_connection

UTC = timezone.utc
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
NEW_TIME = datetime(2026, 12, 8, 19, 0, tzinfo=UTC)  # 21:00 in Israel
BASE = "http://127.0.0.1:8000"
CONTACT = "contact an Issta representative"


class FakeSuppliers:
    def __init__(self, status=200):
        self.bodies = []
        self.status = status
        self.client = httpx2.Client(base_url="http://127.0.0.1:9", transport=httpx2.MockTransport(self.handle))

    def handle(self, request):
        assert request.url.path == "/seat-holds/expire"
        self.bodies.append(json.loads(request.content))
        return httpx2.Response(self.status, json={"released": 0})


@pytest.fixture
def api(db, database_url, test_schema):
    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_now] = lambda: NOW
    yield TestClient(app)
    app.dependency_overrides.clear()


def run(db, now=NOW, suppliers=None):
    run_timers(db, (suppliers or FakeSuppliers()).client, now, BASE)


def status_of(db, case_id):
    row = db.execute("SELECT status, token_expires_at FROM case_ WHERE id = %s", (case_id,)).fetchone()
    db.rollback()
    return row


def emails(db, case_id):
    rows = db.execute("SELECT body FROM notification WHERE case_id = %s ORDER BY id", (case_id,)).fetchall()
    db.rollback()
    return [r[0] for r in rows]


def make_delayed(db, case_id):
    db.execute(
        "UPDATE disruption SET type = 'DELAY_5H', new_time = %s "
        "WHERE id = (SELECT disruption_id FROM case_ WHERE id = %s)",
        (NEW_TIME, case_id),
    )
    db.execute(
        "UPDATE segment SET status = 'time_changed' WHERE booking_id = (SELECT booking_id FROM case_ WHERE id = %s)",
        (case_id,),
    )
    db.execute(
        "UPDATE case_ SET token_expires_at = %s WHERE id = (SELECT id FROM case_ WHERE status = 'OFFERED')",
        (NEW_TIME,),
    )
    db.commit()


def open_case(db, age=timedelta(minutes=10), **kwargs):
    case_id = add_case(db, **kwargs)
    db.execute("UPDATE case_ SET opened_at = %s WHERE id = %s", (NOW - age, case_id))
    db.commit()
    return case_id


def offered(db, expires=(NOW,), **kwargs):
    alternatives = tuple(
        {"flight_number": f"6H90{i}", "scheduled_time": NOW + timedelta(days=3, hours=i), "expires_at": e,
         "compensation": "0.00", "hold_id": str(11 + i)}
        for i, e in enumerate(expires)
    )
    kwargs.setdefault("token_expires_at", NOW + timedelta(days=14))
    return add_offered_case(db, alternatives=alternatives, refund=("920.00", "0.00"), **kwargs)


# ---------- OPEN over 10 minutes ----------


def test_open_for_10_minutes_gets_the_contact_email_once(db):
    case_id = open_case(db)

    run(db)
    run(db)

    assert status_of(db, case_id) == ("CONTACT", None)
    [body] = emails(db, case_id)
    assert CONTACT in body


def test_open_for_less_than_10_minutes_is_left_alone(db):
    case_id = open_case(db, age=timedelta(minutes=9, seconds=59))

    run(db)

    assert status_of(db, case_id)[0] == "OPEN"
    assert emails(db, case_id) == []


def test_offers_that_arrive_late_are_ignored(db):
    case_id = open_case(db)
    run(db)

    result = store_offers(db, case_id, [RefundOffer(kind="REFUND", refund_amount="1.00", compensation_amount="0.00")], NOW, BASE)

    assert result.status == "duplicate"
    assert status_of(db, case_id) == ("CONTACT", None)
    assert len(emails(db, case_id)) == 1


def test_a_delayed_case_over_10_minutes_is_told_the_refund_rule_and_need_not_act(db):
    case_id = open_case(db)
    make_delayed(db, case_id)

    run(db)

    [body] = emails(db, case_id)
    assert "departs at 2026-12-08 21:00 (Israel time)" in body
    assert "You do not need to do anything" in body
    assert "Under section 7(b), for a delay of 5 hours or more you may also choose a refund." in body
    assert "For a refund, please contact an Issta representative." in body


def test_a_delayed_case_after_the_new_time_is_not_told_it_departs(db):
    case_id = open_case(db)
    make_delayed(db, case_id)

    run(db, now=NEW_TIME + timedelta(minutes=1))

    [body] = emails(db, case_id)
    assert "departs at" not in body and CONTACT not in body


# ---------- expired offers ----------


def test_expired_offers_become_contact_and_the_refund_lasts_14_days(db):
    case = offered(db, expires=(NOW - timedelta(hours=1), NOW))

    run(db)
    run(db)

    assert status_of(db, case.case_id) == ("CONTACT", NOW + timedelta(days=14))
    refund_expires = db.execute("SELECT expires_at FROM offer WHERE id = %s", (case.offer_ids[-1],)).fetchone()[0]
    db.rollback()
    assert refund_expires == NOW + timedelta(days=14)
    [body] = emails(db, case.case_id)
    assert CONTACT in body and "920.00 NIS" in body and f"{BASE}/offers/{case.token}" in body


def test_one_live_alternative_keeps_the_case_offered(db):
    case = offered(db, expires=(NOW, NOW + timedelta(seconds=1)))

    run(db)

    assert status_of(db, case.case_id)[0] == "OFFERED"
    assert emails(db, case.case_id) == []


def test_an_expired_delay_offer_says_no_action_is_needed(db):
    case = offered(db)
    make_delayed(db, case.case_id)

    run(db)

    assert status_of(db, case.case_id) == ("CONTACT", NEW_TIME)
    [body] = emails(db, case.case_id)
    assert "You do not need to do anything: your flight departs at 2026-12-08 21:00" in body
    assert f"{BASE}/offers/{case.token}" in body
    assert "representative" not in body


def test_an_expired_delay_offer_after_the_new_time_sends_nothing(db):
    case = offered(db)
    make_delayed(db, case.case_id)

    run(db, now=NEW_TIME)

    assert status_of(db, case.case_id)[0] == "CONTACT"
    assert emails(db, case.case_id) == []


def test_a_late_click_gets_409_and_the_refund_still_works(db, api):
    case = offered(db)
    run(db)

    late = api.post(f"/offers/{case.token}/choose", data={"offer_id": str(case.offer_ids[0])}, follow_redirects=False)
    refund = api.post(f"/offers/{case.token}/choose", data={"offer_id": str(case.offer_ids[1])}, follow_redirects=False)

    assert late.status_code == 409
    assert refund.status_code == 303


def test_a_contact_case_shows_no_alternative_buttons_even_before_the_hold_time(db, api):
    case = offered(db, expires=(NOW + timedelta(hours=5),), status="CONTACT")

    page = api.get(f"/offers/{case.token}")
    click = api.post(f"/offers/{case.token}/choose", data={"offer_id": str(case.offer_ids[0])}, follow_redirects=False)

    assert page.status_code == 200
    assert "Choose this flight" not in page.text and "We are holding" not in page.text
    assert "Choose the refund" in page.text
    assert click.status_code == 409


def test_a_click_that_holds_the_lock_first_wins_over_the_timer(db, database_url, test_schema):
    case = offered(db)
    with new_connection(database_url, test_schema) as click, new_connection(database_url, test_schema) as timer:
        click.execute("SELECT 1 FROM case_ WHERE id = %s FOR UPDATE", (case.case_id,))
        thread = threading.Thread(target=run, args=(timer,))
        thread.start()
        thread.join(0.5)
        assert thread.is_alive()  # the timer waits for the click
        click.execute(
            "UPDATE case_ SET status = 'CHOSEN', chosen_offer_id = %s WHERE id = %s", (case.offer_ids[0], case.case_id)
        )
        click.commit()
        thread.join(10)

    assert status_of(db, case.case_id)[0] == "CHOSEN"
    assert emails(db, case.case_id) == []


def test_two_timer_runs_at_once_send_one_email(db, database_url, test_schema):
    case = offered(db)
    with new_connection(database_url, test_schema) as one, new_connection(database_url, test_schema) as two:
        threads = [threading.Thread(target=run, args=(c,)) for c in (one, two)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)

    assert len(emails(db, case.case_id)) == 1


# ---------- expired holds ----------


def test_the_timer_asks_to_release_but_keeps_the_hold_of_a_waiting_choice(db):
    offered(db, status="CHOSEN", chosen=0)
    suppliers = FakeSuppliers()

    run(db, suppliers=suppliers)

    assert suppliers.bodies == [{"now": "2026-12-05T09:00:00Z", "keep_hold_ids": [11]}]


def test_a_supplier_that_fails_does_not_stop_the_emails(db):
    case = offered(db)

    run(db, suppliers=FakeSuppliers(status=500))

    assert len(emails(db, case.case_id)) == 1


def test_a_reopened_informed_case_starts_its_10_minutes_again(db):
    from app.cases import reopen_informed_cases

    case_id = open_case(db, age=timedelta(days=2), status="INFORMED")
    disruption_id, flight_id = db.execute(
        "SELECT d.id, d.flight_id FROM case_ c JOIN disruption d ON d.id = c.disruption_id WHERE c.id = %s", (case_id,)
    ).fetchone()
    reopen_informed_cases(db, disruption_id, flight_id, departed=False, delayed=False)
    db.commit()

    assert db.execute("SELECT opened_at > now() - interval '1 minute' FROM case_ WHERE id = %s", (case_id,)).fetchone()[0]


def test_after_the_holds_ended_and_before_the_timer_an_alternative_is_409_and_the_refund_works(db, api):
    case = offered(db, expires=(NOW + timedelta(hours=1),))
    app.dependency_overrides[get_now] = lambda: NOW + timedelta(hours=2)  # the hold ended; no timer run yet

    late = api.post(f"/offers/{case.token}/choose", data={"offer_id": str(case.offer_ids[0])}, follow_redirects=False)
    refund = api.post(f"/offers/{case.token}/choose", data={"offer_id": str(case.offer_ids[1])}, follow_redirects=False)

    assert late.status_code == 409
    assert refund.status_code == 303
