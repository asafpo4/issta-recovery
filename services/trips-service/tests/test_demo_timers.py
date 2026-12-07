"""PR 10.5: the three timer buttons of the demo page. Local only, same-site, and only the three values.

The agent and suppliers-sim are fakes on MockTransport. The clock is fixed at NOW; a button moves it.
"""

import json
from datetime import datetime, timedelta, timezone

import httpx2
import pytest
from fastapi.testclient import TestClient

from app.agent import get_agent_client
from app.config import get_settings
from app.demo import get_demo_client
from app.internal import get_now
from app.main import app
from app.webhooks import get_db
from tests.helpers import FakeAgent, add_case, add_offered_case, new_connection

UTC = timezone.utc
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
FORM = {"content-type": "application/x-www-form-urlencoded"}
TABLES = ["flight", "booking", "segment", "disruption", "case_", "offer", "notification"]


class FakeSuppliers:
    def __init__(self):
        self.requests = []
        self.client = httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(self.handle))

    def handle(self, request):
        self.requests.append(request)
        return httpx2.Response(200, json={"released": 0})


@pytest.fixture
def suppliers():
    return FakeSuppliers()


@pytest.fixture
def api(db, database_url, test_schema, suppliers):
    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_now] = lambda: NOW
    app.dependency_overrides[get_demo_client] = lambda: suppliers.client
    yield TestClient(app)
    app.dependency_overrides.clear()


def use_agent(agent):
    app.dependency_overrides[get_agent_client] = lambda: agent.client
    return agent


def press(api, shift, **headers):
    content = b"shift=" + str(shift).encode() if shift is not None else b""
    return api.post("/demo/timers", content=content, headers={**FORM, **headers}, follow_redirects=False)


def status(db, case_id):
    row = db.execute("SELECT status FROM case_ WHERE id = %s", (case_id,)).fetchone()[0]
    db.rollback()
    return row


def snapshot(database_url, test_schema):
    with new_connection(database_url, test_schema) as conn:
        return {t: conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in TABLES}


def open_case_aged(db, minutes):
    case_id = add_case(db)
    db.execute("UPDATE case_ SET opened_at = %s WHERE id = %s", (NOW - timedelta(minutes=minutes), case_id))
    db.commit()
    return case_id


def offered_with_1_hour_hold(db):
    alternatives = ({"flight_number": "6H900", "scheduled_time": NOW + timedelta(days=3),
                     "expires_at": NOW + timedelta(hours=1), "compensation": "0.00"},)
    return add_offered_case(db, alternatives=alternatives, refund=("920.00", "0.00"),
                            token_expires_at=NOW + timedelta(days=14))


# ---------- the page ----------


def test_the_page_has_the_three_buttons_and_the_note_and_no_resend_button(api):
    html = api.get("/demo").text
    for label in ("Run timers now", "Run timers as 11 minutes later", "Run timers as 25 hours later"):
        assert label in html
    assert "affect all local cases" in html
    assert "Send job again" not in html


# ---------- what each button does ----------


def test_run_timers_now_retries_a_waiting_choice(api, db):
    case = offered_with_1_hour_hold(db)
    db.execute("UPDATE case_ SET status = 'CHOSEN', chosen_offer_id = %s, chosen_at = %s WHERE id = %s",
               (case.offer_ids[0], NOW - timedelta(hours=1), case.case_id))
    db.commit()
    agent = use_agent(FakeAgent())

    response = press(api, 0)

    assert response.status_code == 303 and response.headers["location"] == "/demo"
    assert status(db, case.case_id) == "DONE"
    assert len(agent.requests) == 1


def test_run_timers_now_does_not_close_an_open_case_that_is_9_minutes_old(api, db):
    case_id = open_case_aged(db, minutes=9)

    press(api, 0)

    assert status(db, case_id) == "OPEN"


def test_11_minutes_later_closes_that_same_case(api, db):
    case_id = open_case_aged(db, minutes=9)

    press(api, 11)

    assert status(db, case_id) == "CONTACT"


def test_25_hours_later_expires_the_held_offers(api, db):
    case = offered_with_1_hour_hold(db)

    press(api, 0)
    assert status(db, case.case_id) == "OFFERED"

    press(api, 1500)
    assert status(db, case.case_id) == "CONTACT"


def test_each_button_sends_the_expiry_call_to_suppliers_sim(api, suppliers):
    press(api, 0)

    assert [r.url.path for r in suppliers.requests] == ["/seat-holds/expire"]


def test_a_waiting_choice_that_fails_again_keeps_the_page_working(api, db):
    case = offered_with_1_hour_hold(db)
    db.execute("UPDATE case_ SET status = 'CHOSEN', chosen_offer_id = %s, chosen_at = %s WHERE id = %s",
               (case.offer_ids[0], NOW - timedelta(hours=1), case.case_id))
    db.commit()
    use_agent(FakeAgent(lambda r: httpx2.Response(502, json={})))

    response = press(api, 0)

    assert response.status_code == 303
    assert status(db, case.case_id) == "CHOSEN"


# ---------- the same protections as the other demo buttons ----------


@pytest.mark.parametrize("body", [b"shift=5", b"shift=", b"shift=0&shift=11", b"shift=0.0", b"shift=-1500", b"junk"])
def test_only_the_three_values_are_accepted(api, db, database_url, test_schema, body):
    case_id = open_case_aged(db, minutes=20)
    before = snapshot(database_url, test_schema)

    response = api.post("/demo/timers", content=body, headers=FORM, follow_redirects=False)

    assert response.status_code == 404
    assert snapshot(database_url, test_schema) == before
    assert status(db, case_id) == "OPEN"


def test_no_value_at_all_is_404(api, db):
    assert press(api, None).status_code == 404


def test_under_aws_the_page_is_404_and_nothing_runs(api, db, suppliers, monkeypatch):
    case_id = open_case_aged(db, minutes=20)
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")
    get_settings.cache_clear()

    response = press(api, 11)

    assert response.status_code == 404
    assert status(db, case_id) == "OPEN" and suppliers.requests == []


@pytest.mark.parametrize("site", ["cross-site", "same-site", "none-of-ours"])
def test_a_request_from_another_site_is_refused_and_runs_nothing(api, db, suppliers, site):
    case_id = open_case_aged(db, minutes=20)

    response = press(api, 11, **{"Sec-Fetch-Site": site})

    assert response.status_code == 403
    assert status(db, case_id) == "OPEN" and suppliers.requests == []


def test_a_request_from_the_same_origin_is_allowed(api, db):
    case_id = open_case_aged(db, minutes=20)

    assert press(api, 11, **{"Sec-Fetch-Site": "same-origin"}).status_code == 303
    assert status(db, case_id) == "CONTACT"
