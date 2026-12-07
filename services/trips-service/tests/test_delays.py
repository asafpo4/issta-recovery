"""PR 9.3a: a delay of 2h to under 5h and an early departure of more than 5h are stored (no job, no agent).

A later cancellation replaces a DELAY_2H (it is handled as new, with a job) or adds one contact notice
after an EARLY (no job). Nothing else replaces anything. suppliers-sim is a fake; the queue is moto.
"""

from datetime import datetime, timedelta, timezone

import boto3
import httpx2
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from app import queue
from app.config import get_settings
from app.main import app
from app.offers import CaseConflict, store_offers
from app.suppliers import get_suppliers_client
from app.webhooks import get_db, get_sqs
from tests.helpers import add_flight_with_booking, add_booking_on_flight, count_rows, new_connection

KEY = "test-webhook-key-0123456789"
PATH = "/webhooks/flight-status"
SCHEDULED = datetime(2026, 12, 8, 13, 30, tzinfo=timezone.utc)  # 15:30 in Israel
LOCAL_SCHEDULED = datetime(2026, 12, 8, 15, 30)  # the feed's own spelling: Israel time, no zone

EXPECTED_DELAY_2H = "\n".join(
    [
        "Your flight 123, Ben Gurion to TLV, is delayed.",
        "New time: 2026-12-08 18:00 (Israel time).",
        "Under section 7(a) of the Aviation Services Law (2012), a delay of 2 hours or more entitles you to food, drinks and communication.",
        "Under section 7(b), a delay of 5 hours or more also gives a refund or a replacement flight, your choice.",
    ]
)
EXPECTED_EARLY = "\n".join(
    [
        "Your flight 123, Ben Gurion to TLV, now departs earlier than planned.",
        "New time: 2026-12-08 10:29 (Israel time).",
        "Under section 8(a) of the Aviation Services Law (2012): if it is brought forward by more than 5 hours and you were told less than 14 days before the original time, you may be entitled to a refund or a replacement flight.",
        "Under section 8(b), if it is brought forward by more than 8 hours, compensation may also be owed.",
        "Please contact an Issta representative for a refund, a replacement flight or compensation.",
    ]
)
EXPECTED_CANCEL_AFTER_EARLY = "\n".join(
    [
        "Your flight 123, Ben Gurion to TLV, is cancelled.",
        "Compensation may be owed. Please contact an Issta representative.",
    ]
)


def row(minutes=0, status="ON TIME", number="123"):
    """A feed row whose updated time is `minutes` after the scheduled time (negative = earlier)."""
    updated = LOCAL_SCHEDULED + timedelta(minutes=minutes)
    return {
        "CHFLTN": number,
        "CHAORD": "D",
        "CHSTOL": LOCAL_SCHEDULED.isoformat(),
        "CHPTOL": updated.isoformat(),
        "CHRMINE": status,
    }


class FakeSuppliers:
    def __init__(self):
        self.calls = []
        self.client = httpx2.Client(base_url="http://127.0.0.1:9", transport=httpx2.MockTransport(self.handle))

    def handle(self, request):
        self.calls.append(request)
        return httpx2.Response(200, json={"status": "cancelled"})


@pytest.fixture(autouse=True)
def empty_queue_url_cache():
    queue.clear_queue_url_cache()
    yield
    queue.clear_queue_url_cache()


@pytest.fixture
def sqs():
    with mock_aws():
        yield boto3.client("sqs", region_name="us-east-1")


@pytest.fixture
def suppliers():
    return FakeSuppliers()


@pytest.fixture
def api(db, database_url, test_schema, sqs, suppliers):
    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_sqs] = lambda: sqs
    app.dependency_overrides[get_suppliers_client] = lambda: suppliers.client
    yield TestClient(app)
    app.dependency_overrides.clear()


def post(api, rows):
    return api.post(PATH, json={"rows": rows}, headers={"X-Webhook-Key": KEY})


def airline(api):
    body = {
        "type": "CNL",
        "flight_number": "123",
        "direction": "D",
        "scheduled_time": "2026-12-08T13:30:00Z",
        "notice_at": "2026-12-02T10:00:00Z",
    }
    return api.post("/webhooks/airline", json=body, headers={"X-Webhook-Key": KEY})


def book(db, passengers=1):
    flight_id = add_flight_with_booking(db, flight_number="123", scheduled_time=SCHEDULED)
    for _ in range(passengers - 1):
        add_booking_on_flight(db, flight_id=flight_id)
    return flight_id


def job_count(sqs) -> int:
    url = queue.queue_url(sqs, get_settings())
    attributes = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["All"])["Attributes"]
    return int(attributes["ApproximateNumberOfMessages"])


def state(db):
    """(disruption type, new_time, case statuses, notification bodies, segment statuses), committed values only."""
    db.commit()
    disruption = db.execute("SELECT type, new_time FROM disruption").fetchall()
    cases = [status for (status,) in db.execute("SELECT status FROM case_ ORDER BY id")]
    bodies = [body for (body,) in db.execute("SELECT body FROM notification ORDER BY id")]
    segments = [status for (status,) in db.execute("SELECT status FROM segment ORDER BY id")]
    return disruption, cases, bodies, segments


# --- a delay of 2h to under 5h ---


def test_a_delay_of_2h_is_stored_with_informed_cases_its_text_and_no_job(api, db, sqs, suppliers):
    book(db)

    response = post(api, [row(150)])

    assert response.json()["accepted"] == 1
    assert response.json()["delayed_2h"] == 1
    disruption, cases, bodies, segments = state(db)
    assert disruption == [("DELAY_2H", SCHEDULED + timedelta(minutes=150))]
    assert cases == ["INFORMED"]
    assert bodies == [EXPECTED_DELAY_2H]
    assert segments == ["confirmed"]  # the flight still flies: its legs are not cancelled
    assert job_count(sqs) == 0
    assert suppliers.calls == []  # no seats are blocked for a delay of 2h


def test_the_same_delay_again_changes_nothing(api, db):
    book(db)
    post(api, [row(150)])

    response = post(api, [row(150)])

    assert response.json()["duplicate"] == 1
    _, cases, bodies, _ = state(db)
    assert (cases, len(bodies)) == (["INFORMED"], 1)


def test_a_later_delay_or_a_conflict_changes_nothing(api, db, sqs, suppliers):
    book(db)
    post(api, [row(150)])

    later_delay = post(api, [row(200)])
    conflict = post(api, [row(0, status="CANCELED"), row(0, status="ON TIME")])

    assert later_delay.json()["duplicate"] == 1
    assert conflict.json()["duplicate"] == 1
    disruption, cases, bodies, _ = state(db)
    assert [kind for kind, _ in disruption] == ["DELAY_2H"]
    assert (len(cases), len(bodies)) == (1, 1)
    assert job_count(sqs) == 0
    assert len(suppliers.calls) == 1  # the conflict blocks seats (PR 8.3); the delay did not


def test_a_cancellation_after_a_delay_of_2h_replaces_it_and_sends_one_job(api, db, sqs, suppliers):
    book(db)
    post(api, [row(150)])

    replaced = post(api, [row(0, status="CANCELED")])
    again = post(api, [row(0, status="CANCELED")])

    assert replaced.json()["accepted"] == 1
    assert again.json()["duplicate"] == 1
    disruption, cases, bodies, segments = state(db)
    assert [kind for kind, _ in disruption] == ["CANCELLED"]
    assert cases == ["OPEN"]
    assert segments == ["cancelled"]
    assert len(bodies) == 1  # the delay text stays as history; the offers come from the agent
    assert job_count(sqs) == 1
    assert len(suppliers.calls) == 2  # both reports block; the block is idempotent


def test_an_airline_cancellation_after_a_delay_of_2h_also_replaces_it(api, db, sqs):
    book(db)
    post(api, [row(150)])

    assert airline(api).status_code == 202

    _, cases, _, _ = state(db)
    assert cases == ["OPEN"]
    assert job_count(sqs) == 1


def test_a_case_replaced_from_informed_takes_the_agent_offers(api, db):
    book(db)
    post(api, [row(150)])
    post(api, [row(0, status="CANCELED")])
    case_id = db.execute("SELECT id FROM case_").fetchone()[0]

    result = store_offers(db, case_id, [], datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc), "http://127.0.0.1:8000")

    assert result.status == "stored"  # the old delay notice does not count as "already answered"


def test_an_informed_case_refuses_offers(api, db):
    book(db)
    post(api, [row(150)])
    case_id = db.execute("SELECT id FROM case_").fetchone()[0]

    with pytest.raises(CaseConflict):
        store_offers(db, case_id, [], datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc), "http://127.0.0.1:8000")


# --- early departure of more than 5h ---


def test_an_early_departure_of_more_than_5h_opens_contact_cases_with_its_text(api, db, sqs, suppliers):
    book(db, passengers=1)
    book_second = add_booking_on_flight(db, flight_id=db.execute("SELECT id FROM flight").fetchone()[0])
    assert book_second

    response = post(api, [row(-301)])

    assert response.json()["accepted"] == 1
    disruption, cases, bodies, segments = state(db)
    assert disruption == [("EARLY", SCHEDULED - timedelta(minutes=301))]
    assert cases == ["CONTACT", "CONTACT"]
    assert bodies == [EXPECTED_EARLY, EXPECTED_EARLY]
    assert segments == ["confirmed", "confirmed"]
    assert job_count(sqs) == 0
    assert suppliers.calls == []


def test_an_early_departure_of_exactly_5h_is_not_stored(api, db):
    book(db)

    response = post(api, [row(-300)])

    assert response.json()["accepted"] == 0
    assert state(db)[0] == []


def test_a_cancellation_after_an_early_departure_adds_one_contact_notice_per_case(api, db, sqs, suppliers):
    flight_id = book(db)
    add_booking_on_flight(db, flight_id=flight_id)
    post(api, [row(-301)])

    first = post(api, [row(0, status="CANCELED")])
    again = post(api, [row(0, status="CANCELED")])

    assert first.json()["accepted"] == 1
    assert again.json()["duplicate"] == 1
    disruption, cases, bodies, segments = state(db)
    assert [kind for kind, _ in disruption] == ["EARLY"]
    assert cases == ["CONTACT", "CONTACT"]
    assert bodies == [EXPECTED_EARLY, EXPECTED_EARLY, EXPECTED_CANCEL_AFTER_EARLY, EXPECTED_CANCEL_AFTER_EARLY]
    assert segments == ["cancelled", "cancelled"]
    assert job_count(sqs) == 0  # contact cases never get a job
    assert len(suppliers.calls) == 2  # both reports block; the block is idempotent


def test_after_an_early_departure_a_delay_or_a_conflict_changes_nothing(api, db, sqs):
    book(db)
    post(api, [row(-301)])

    post(api, [row(150)])
    post(api, [row(0, status="CANCELED"), row(0, status="ON TIME")])

    disruption, cases, bodies, _ = state(db)
    assert [kind for kind, _ in disruption] == ["EARLY"]
    assert (cases, len(bodies)) == (["CONTACT"], 1)


# --- a cancellation is still handled as before, and the bands above 2h ---


def test_a_delay_of_8h_is_a_cancellation(api, db, sqs, suppliers):
    book(db)

    response = post(api, [row(480)])

    assert response.json()["accepted"] == 1
    disruption, cases, _, _ = state(db)
    assert [kind for kind, _ in disruption] == ["CANCELLED"]
    assert cases == ["OPEN"]
    assert job_count(sqs) == 1
    assert len(suppliers.calls) == 1
