"""PR 9.3b: a delay of 5h to under 8h (offers and a job), its later reports, its texts and the choice.

suppliers-sim and agent-service are fakes, the queue is moto, and the clock is fixed.
"""

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import boto3
import httpx2
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from app import queue
from app.agent import get_agent_client
from app.config import get_settings
from app.internal import get_now
from app.main import app
from app.offers import AlternativeOffer, RefundOffer, store_offers
from app.suppliers import get_suppliers_client
from app.webhooks import get_db, get_received_at, get_sqs
from tests.helpers import FakeAgent, add_flight_with_booking, add_segment, new_connection

KEY = "test-webhook-key-0123456789"
BASE = "http://127.0.0.1:8000"
SCHEDULED = datetime(2026, 12, 8, 13, 30, tzinfo=timezone.utc)  # 15:30 in Israel
LOCAL_SCHEDULED = datetime(2026, 12, 8, 15, 30)
NEW_TIME = SCHEDULED + timedelta(minutes=330)  # 21:00 in Israel
BEFORE = datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)

HEADER = [
    "Your flight 123, Ben Gurion to TLV, is delayed.",
    "New time: 2026-12-08 21:00 (Israel time).",
]
RIGHTS = [
    "Under section 7(a) of the Aviation Services Law (2012) you are entitled to food, drinks and communication.",
    "Under section 7(b), for a delay of 5 hours or more you may choose a refund or a replacement flight.",
    "If the replacement flight you choose departs the next day, you are also entitled to lodging and transport.",
]
CONTACT = "Please contact an Issta representative."
DEPARTED_TEXT = "\n".join(HEADER + RIGHTS + [CONTACT])
CANCEL_NOTICE = "\n".join(
    ["Your flight 123, Ben Gurion to TLV, is cancelled.", "Compensation may be owed. " + CONTACT]
)


def row(minutes=330, status="DELAYED", number="123", scheduled=LOCAL_SCHEDULED):
    return {
        "CHFLTN": number,
        "CHAORD": "D",
        "CHSTOL": scheduled.isoformat(),
        "CHPTOL": (scheduled + timedelta(minutes=minutes)).isoformat(),
        "CHRMINE": status,
    }


CANCELED = row(0, status="CANCELED")


class World:
    """The fakes of one test. `now` is the moment the feed is received and the traveler clicks."""

    def __init__(self, sqs):
        self.sqs = sqs
        self.now = BEFORE
        self.blocks = []
        self.jobs_when_blocking = []
        self.agent = FakeAgent()
        self.suppliers = httpx2.Client(base_url="http://127.0.0.1:9", transport=httpx2.MockTransport(self._block))

    def _block(self, request):
        self.jobs_when_blocking.append(self.job_count())
        self.blocks.append(json.loads(request.content))
        return httpx2.Response(200, json={"status": "cancelled"})

    def job_count(self) -> int:
        url = queue.queue_url(self.sqs, get_settings())
        attributes = self.sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["All"])["Attributes"]
        return int(attributes["ApproximateNumberOfMessages"])

    def jobs(self) -> list[dict]:
        url = queue.queue_url(self.sqs, get_settings())
        messages = self.sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10).get("Messages", [])
        return [json.loads(m["Body"]) for m in messages]


@pytest.fixture(autouse=True)
def empty_queue_url_cache():
    queue.clear_queue_url_cache()
    yield
    queue.clear_queue_url_cache()


@pytest.fixture
def world():
    with mock_aws():
        yield World(boto3.client("sqs", region_name="us-east-1"))


@pytest.fixture
def api(db, database_url, test_schema, world):
    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_sqs] = lambda: world.sqs
    app.dependency_overrides[get_suppliers_client] = lambda: world.suppliers
    app.dependency_overrides[get_received_at] = lambda: world.now
    app.dependency_overrides[get_now] = lambda: world.now
    app.dependency_overrides[get_agent_client] = lambda: world.agent.client
    yield TestClient(app)
    app.dependency_overrides.clear()


def post(api, *rows):
    response = api.post("/webhooks/flight-status", json={"rows": list(rows)}, headers={"X-Webhook-Key": KEY})
    assert response.status_code == 200
    return response.json()


def book(db, number="123"):
    """One booking: this outbound flight and a return flight 456. Returns (flight id, return flight id)."""
    flight_id = add_flight_with_booking(db, flight_number=number, scheduled_time=SCHEDULED)
    booking_id = db.execute("SELECT booking_id FROM segment WHERE flight_id = %s", (flight_id,)).fetchone()[0]
    return_id = db.execute(
        "INSERT INTO flight (flight_number, direction, airport_code, scheduled_time) "
        "VALUES ('456', 'D', 'TLV', %s) RETURNING id",
        (SCHEDULED + timedelta(days=5),),
    ).fetchone()[0]
    add_segment(db, booking_id=booking_id, flight_id=return_id, leg="return")
    return flight_id, return_id


RETURN_CANCELED = row(0, status="CANCELED", number="456", scheduled=LOCAL_SCHEDULED + timedelta(days=5))


def values(db, query):
    db.commit()
    return [r[0] for r in db.execute(query).fetchall()]


def types(db):
    return values(db, "SELECT type FROM disruption ORDER BY id")


def statuses(db):
    return values(db, "SELECT status FROM case_ ORDER BY id")


def bodies(db):
    return values(db, "SELECT body FROM notification ORDER BY id")


def segments(db):
    return values(db, "SELECT status FROM segment ORDER BY id")


# --- recording ---


def test_a_delay_of_5h_blocks_the_seats_then_sends_one_job(api, db, world):
    book(db)

    answer = post(api, row())

    assert answer["accepted"] == 1
    assert (types(db), statuses(db), bodies(db)) == (["DELAY_5H"], ["OPEN"], [])
    assert segments(db) == ["time_changed", "confirmed"]
    assert len(world.blocks) == 1
    assert world.jobs_when_blocking == [0]
    (job,) = world.jobs()
    assert job["type"] == "DELAY_5H"
    assert job["new_time"] == "2026-12-08T19:00:00Z"
    assert job["flight"]["scheduled_time"] == "2026-12-08T13:30:00Z"
    assert [(c["status"], c["leg"]) for c in job["cases"]] == [("OPEN", "outbound")]


def test_a_cancellation_job_has_no_new_time(api, db, world):
    book(db)

    post(api, CANCELED)

    (job,) = world.jobs()
    assert job["type"] == "CANCELLED"
    assert "new_time" not in job


def test_the_same_delay_again_sends_no_second_job(api, db, world):
    book(db)
    post(api, row())

    assert post(api, row())["duplicate"] == 1
    assert world.job_count() == 1


def test_after_the_scheduled_time_but_before_the_new_time_there_are_still_offers(api, db, world):
    book(db)
    world.now = SCHEDULED + timedelta(hours=2)

    post(api, row())

    assert (types(db), statuses(db), world.job_count()) == (["DELAY_5H"], ["OPEN"], 1)


@pytest.mark.parametrize("now", [NEW_TIME, NEW_TIME + timedelta(hours=1)])
def test_once_the_new_time_has_passed_it_is_a_contact_with_no_job(api, db, world, now):
    book(db)
    world.now = now

    post(api, row())
    post(api, row())

    assert types(db) == ["DELAY_5H_DEPARTED"]
    assert statuses(db) == ["CONTACT"]
    assert bodies(db) == [DEPARTED_TEXT]
    assert segments(db) == ["time_changed", "confirmed"]
    assert world.job_count() == 0


# --- later reports ---


def test_a_delay_of_5h_replaces_a_delay_of_2h(api, db, world):
    book(db)
    post(api, row(150))

    assert post(api, row())["accepted"] == 1

    assert (types(db), statuses(db)) == (["DELAY_5H"], ["OPEN"])
    assert segments(db) == ["time_changed", "confirmed"]
    assert world.job_count() == 1
    assert values(db, "SELECT new_time FROM disruption") == [NEW_TIME]


def test_a_departed_delay_of_5h_replaces_a_delay_of_2h_with_a_contact(api, db, world):
    book(db)
    post(api, row(150))
    world.now = NEW_TIME

    post(api, row())

    assert (types(db), statuses(db)) == (["DELAY_5H_DEPARTED"], ["CONTACT"])
    assert bodies(db)[1:] == [DEPARTED_TEXT]
    assert world.job_count() == 0


@pytest.mark.parametrize("now", [BEFORE, NEW_TIME])
def test_a_cancellation_after_a_delay_of_5h_adds_one_notice_and_nothing_else(api, db, world, now):
    book(db)
    world.now = now
    post(api, row())
    jobs, before = world.job_count(), bodies(db)

    first = post(api, CANCELED)
    again = post(api, CANCELED)

    assert (first["accepted"], again["duplicate"]) == (1, 1)
    assert bodies(db) == before + [CANCEL_NOTICE]
    assert segments(db) == ["cancelled", "confirmed"]
    assert world.job_count() == jobs


def test_nothing_else_replaces_a_delay_of_5h(api, db, world):
    book(db)
    post(api, row())

    post(api, row(150))
    post(api, row(-400))
    post(api, CANCELED, row(0, status="ON TIME"))

    assert (types(db), bodies(db), world.job_count()) == (["DELAY_5H"], [], 1)


# --- a delay of 2h is not an "earlier case" ---


def test_a_traveler_informed_of_a_delay_still_gets_offers_when_the_return_is_cancelled(api, db, world):
    book(db)
    post(api, row(150))

    post(api, RETURN_CANCELED)

    assert statuses(db) == ["INFORMED", "OPEN"]


def test_a_replaced_delay_of_a_traveler_with_another_case_is_a_contact_with_its_email(api, db, world):
    book(db)
    post(api, row(150))
    post(api, RETURN_CANCELED)

    post(api, CANCELED)

    assert statuses(db) == ["CONTACT", "OPEN"]
    assert bodies(db)[-1] == "Your flight was cancelled.\nWe could not prepare an offer for you. " + CONTACT


# --- the offers, the page and the choice ---


def offered(api, db, world):
    """A DELAY_5H case with one alternative and a refund, as agent-service will post them (9.4)."""
    book(db)
    post(api, row())
    case_id = values(db, "SELECT id FROM case_")[0]
    alternative = AlternativeOffer(
        kind="ALTERNATIVE",
        flight_number="789",
        direction="D",
        airport_code="TLV",
        scheduled_time=datetime(2026, 12, 9, 6, 0, tzinfo=timezone.utc),
        hold_id=7,
        compensation_amount=Decimal("0"),
        expires_at=datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc),
    )
    refund = RefundOffer(kind="REFUND", refund_amount=Decimal("1840"), compensation_amount=Decimal("0"))
    store_offers(db, case_id, [alternative, refund], world.now, BASE, "Your flight was cancelled. Old text.")
    token = values(db, "SELECT token FROM case_")[0]
    offer_ids = values(db, "SELECT id FROM offer ORDER BY id")
    return token, offer_ids


def test_the_notification_says_delayed_and_gives_the_rights(api, db, world):
    token, _ = offered(api, db, world)

    (body,) = bodies(db)

    assert body == "\n".join(
        HEADER
        + [
            "We are holding these alternatives for you:",
            "- Flight 789, Ben Gurion to TLV, 2026-12-09 08:00 (Israel time). Compensation: none owed. "
            "Held until 2026-12-08 14:00.",
            "Refund: 1,840.00 NIS. Compensation with the refund: none owed.",
            "",
        ]
        + RIGHTS
        + ["You can also keep your flight: do nothing and you fly at the new time. In that case there is no refund."]
        + ["", f"Choose here: {BASE}/offers/{token}", f"עברית (Hebrew): {BASE}/offers/{token}?lang=he"]
    )
    assert "cancel" not in body.lower()


def test_a_delayed_case_with_no_offers_says_delayed(api, db, world):
    book(db)
    post(api, row())

    store_offers(db, values(db, "SELECT id FROM case_")[0], [], world.now, BASE)

    assert bodies(db) == [
        "\n".join(HEADER + ["We could not prepare an offer for you. " + CONTACT, ""] + RIGHTS)
    ]


def test_the_offer_page_says_delayed_with_the_new_time(api, db, world):
    token, _ = offered(api, db, world)

    html = api.get(f"/offers/{token}").text

    assert "Your flight is delayed" in html
    assert "New time: 2026-12-08 21:00 (Israel time)" in html
    assert "lodging and transport" in html
    assert "cancel" not in html.lower()


def test_choosing_the_alternative_moves_the_delayed_leg(api, db, world):
    token, offer_ids = offered(api, db, world)

    api.post(f"/offers/{token}/choose", data={"offer_id": offer_ids[0]})

    assert statuses(db) == ["DONE"]
    assert values(
        db,
        "SELECT f.flight_number || ' ' || s.status FROM segment s JOIN flight f ON f.id = s.flight_id "
        "ORDER BY s.id",
    ) == ["789 confirmed", "456 confirmed"]


def test_choosing_the_refund_frees_both_legs_and_never_says_cancelled_flight(api, db, world):
    token, offer_ids = offered(api, db, world)

    api.post(f"/offers/{token}/choose", data={"offer_id": offer_ids[1]})

    assert statuses(db) == ["DONE"]
    assert values(db, "SELECT status FROM booking") == ["REFUNDED"]
    assert segments(db) == ["cancelled", "cancelled"]
    assert bodies(db)[-1] == (
        "Your choice is confirmed.\nYour refund is recorded. Refund: 1,840.00 NIS. "
        "Compensation with the refund: none owed."
    )
    assert "cancel" not in api.get(f"/offers/{token}").text.lower()
