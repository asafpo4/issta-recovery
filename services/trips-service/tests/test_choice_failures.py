"""PR 10.3: a choice that fails, the timer's retries, and what the traveler is told."""

from datetime import datetime, timedelta, timezone

import httpx2
import pytest
from fastapi.testclient import TestClient

from app.agent import get_agent_client
from app.internal import get_now
from app.main import app
from app.timers import retry_choices
from app.webhooks import get_db
from tests.helpers import FakeAgent, add_offered_case, new_connection

UTC = timezone.utc
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
LATER = NOW + timedelta(minutes=5)
NEW_TIME = datetime(2026, 12, 8, 19, 0, tzinfo=UTC)  # 21:00 in Israel
KEY = "test-internal-key-0123456789"


@pytest.fixture
def api(db, database_url, test_schema):
    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_now] = lambda: NOW
    yield TestClient(app)
    app.dependency_overrides.clear()


def case_with_offers(db):
    alternatives = tuple(
        {"flight_number": f"6H90{i}", "scheduled_time": NOW + timedelta(days=3, hours=i),
         "expires_at": NOW + timedelta(hours=20), "compensation": "0.00", "hold_id": str(11 + i)}
        for i in range(2)
    )
    return add_offered_case(db, alternatives=alternatives, refund=("920.00", "0.00"),
                            token_expires_at=NOW + timedelta(days=14))


def make_delayed(db, case):
    db.execute("UPDATE disruption SET type = 'DELAY_5H', new_time = %s", (NEW_TIME,))
    db.execute("UPDATE segment SET status = 'time_changed'")
    db.execute("UPDATE case_ SET token_expires_at = %s WHERE id = %s", (NEW_TIME, case.case_id))
    db.commit()


def conflict(request):
    return httpx2.Response(409, json={})


def down(request):
    return httpx2.Response(502, json={"error": {"details": {}}})


def release_failed(request):
    return httpx2.Response(502, json={"error": {"details": {"confirmed": 11, "released": [], "failed_releases": 1}}})


def use(agent):
    app.dependency_overrides[get_agent_client] = lambda: agent.client
    return agent


def click(api, case, index):
    return api.post(f"/offers/{case.token}/choose", data={"offer_id": str(case.offer_ids[index])},
                    follow_redirects=False)


def retry(db, agent, now=LATER):
    retry_choices(db, agent.client, KEY, now)


def row(db, case):
    found = db.execute("SELECT status, chosen_offer_id, choice_attempts FROM case_ WHERE id = %s",
                       (case.case_id,)).fetchone()
    db.rollback()
    return found


def emails(db, case):
    found = db.execute("SELECT body FROM notification WHERE case_id = %s ORDER BY id", (case.case_id,)).fetchall()
    db.rollback()
    return [body for (body,) in found]


# ---------- a: the refund after a failed choice ----------


def test_after_a_failed_choice_the_refund_is_accepted_and_no_alternative(db, api):
    case = case_with_offers(db)
    use(FakeAgent(conflict))
    click(api, case, 0)
    assert row(db, case) == ("CONTACT", None, 0)

    assert click(api, case, 0).status_code == 409
    assert click(api, case, 1).status_code == 409
    agent = use(FakeAgent())
    assert click(api, case, 2).status_code == 303

    assert row(db, case)[:2] == ("DONE", case.offer_ids[2])
    assert agent.body()["confirm_hold_id"] is None


def test_the_failed_choice_releases_every_hold_and_sends_one_email(db, api):
    case = case_with_offers(db)
    agent = use(FakeAgent(conflict))

    click(api, case, 0)

    assert agent.body(1) == {"case_id": case.case_id, "confirm_hold_id": None, "release_hold_ids": [11, 12]}
    [body] = emails(db, case)
    assert "We could not complete your choice" in body
    assert "contact an Issta representative" in body and "920.00 NIS" in body and f"/offers/{case.token}" in body


# ---------- b: a delayed flight ----------


def test_a_delayed_traveler_keeps_the_flight_and_gets_the_refund_link(db, api):
    case = case_with_offers(db)
    make_delayed(db, case)
    use(FakeAgent(conflict))

    click(api, case, 0)

    [body] = emails(db, case)
    assert "You keep your flight and do not need to do anything: it departs at 2026-12-08 21:00" in body
    assert f"/offers/{case.token}" in body
    assert "representative" not in body


# ---------- c: only the timer's retries count ----------


def test_clicking_again_never_uses_up_the_tries(db, api):
    case = case_with_offers(db)
    use(FakeAgent(down))

    for _ in range(5):
        click(api, case, 0)

    assert row(db, case) == ("CHOSEN", case.offer_ids[0], 0)
    assert emails(db, case) == []


def test_the_third_timer_retry_fails_the_choice(db, api):
    case = case_with_offers(db)
    agent = use(FakeAgent(down))
    click(api, case, 0)

    retry(db, agent)
    retry(db, agent)
    assert row(db, case) == ("CHOSEN", case.offer_ids[0], 2)
    retry(db, agent)
    retry(db, agent)

    assert row(db, case) == ("CONTACT", None, 0)
    assert len(emails(db, case)) == 1


def test_after_3_failed_releases_the_choice_is_done(db, api):
    case = case_with_offers(db)
    agent = use(FakeAgent(release_failed))
    click(api, case, 0)

    for _ in range(3):
        retry(db, agent)

    assert row(db, case)[0] == "DONE"
    [body] = emails(db, case)
    assert "Your choice is confirmed" in body


def test_a_refund_whose_releases_keep_failing_is_done_after_3_retries(db, api):
    case = case_with_offers(db)
    agent = use(FakeAgent(down))
    click(api, case, 2)

    for _ in range(3):
        retry(db, agent)

    assert row(db, case)[0] == "DONE"


def test_a_retry_that_works_finishes_the_choice(db, api):
    case = case_with_offers(db)
    use(FakeAgent(down))
    click(api, case, 0)

    retry(db, FakeAgent())

    assert row(db, case)[0] == "DONE"


def test_a_retry_that_gets_409_fails_the_choice_at_once(db, api):
    case = case_with_offers(db)
    use(FakeAgent(down))
    click(api, case, 0)

    retry(db, FakeAgent(conflict))

    assert row(db, case) == ("CONTACT", None, 0)


def test_a_choice_younger_than_a_minute_is_not_retried(db, api):
    case = case_with_offers(db)
    use(FakeAgent(down))
    click(api, case, 0)
    agent = FakeAgent()

    retry(db, agent, now=NOW + timedelta(seconds=59))

    assert agent.requests == []


def test_a_second_retry_of_a_done_case_changes_nothing(db, api):
    case = case_with_offers(db)
    use(FakeAgent(down))
    click(api, case, 0)

    retry(db, FakeAgent())
    again = FakeAgent()
    retry(db, again)

    assert again.requests == [] and len(emails(db, case)) == 1
