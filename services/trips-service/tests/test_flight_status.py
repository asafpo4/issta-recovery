"""POST /webhooks/flight-status: the flight-watcher posts raw feed rows.

suppliers-sim is a MockTransport and the queue is moto: no network.
"""

import json
import logging
from datetime import datetime, timezone

import boto3
import httpx2
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from app import queue
from app.config import get_settings
from app.main import app
from app.suppliers import get_suppliers_client
from app.webhooks import get_db, get_sqs
from tests.helpers import add_booking_on_flight, add_flight_with_booking, count_rows, new_connection

KEY = "test-webhook-key-0123456789"  # the same value as tests/conftest.py
PATH = "/webhooks/flight-status"
# 15:30 in Israel is 13:30 UTC in December.
LOCAL_TIME = "2026-12-08T15:30:00"
FLIGHT_TIME = datetime(2026, 12, 8, 13, 30, tzinfo=timezone.utc)


def row(number="123", status="CANCELED", updated=LOCAL_TIME, scheduled=LOCAL_TIME):
    return {"CHFLTN": number, "CHAORD": "D", "CHSTOL": scheduled, "CHPTOL": updated, "CHRMINE": status}


CONFLICT_ROWS = [row(status="CANCELED"), row(status="ON TIME")]


class FakeSuppliers:
    """Records every call. `down` makes it refuse; `on_call` lets a test look at the world mid-request."""

    def __init__(self):
        self.calls: list[dict] = []
        self.down = False
        self.answer = httpx2.Response(200, json={"status": "cancelled"})
        self.on_call = lambda: None
        self.client = httpx2.Client(base_url="http://127.0.0.1:9", transport=httpx2.MockTransport(self.handle))

    def handle(self, request):
        assert (request.method, request.url.path) == ("POST", "/seat-blocks/cancel")
        self.on_call()
        if self.down:
            raise httpx2.ConnectError("refused")
        self.calls.append(json.loads(request.content))
        return self.answer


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


def post(api, rows, key=KEY):
    return api.post(PATH, json={"rows": rows}, headers={"X-Webhook-Key": key})


def airline_webhook(api):
    body = {
        "type": "CNL",
        "flight_number": "123",
        "direction": "D",
        "scheduled_time": "2026-12-08T13:30:00Z",
        "notice_at": "2026-12-02T10:00:00Z",
    }
    return api.post("/webhooks/airline", json=body, headers={"X-Webhook-Key": KEY})


def job_count(sqs) -> int:
    url = queue.queue_url(sqs, get_settings())
    attributes = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["All"])["Attributes"]
    return int(attributes["ApproximateNumberOfMessages"])


def counts(db) -> tuple[int, int, int]:
    db.commit()  # a new read, so the service's commits are visible
    return count_rows(db, "disruption"), count_rows(db, "case_"), count_rows(db, "notification")


def book(db, number="123"):
    return add_flight_with_booking(db, flight_number=number, scheduled_time=FLIGHT_TIME)


def broken_sqs():
    return boto3.client(
        "sqs",
        region_name="us-east-1",
        endpoint_url="http://127.0.0.1:1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
        config=queue.CLIENT_CONFIG,
    )


# --- key and limits ---


@pytest.mark.parametrize("key", ["", "test-webhook-key-0123456780"])
def test_a_wrong_key_is_401(key):
    # No database override: the request stops at the key check.
    response = post(TestClient(app), [], key=key)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


@pytest.mark.parametrize("body", [{}, {"rows": "x"}, {"rows": [], "more": 1}, {"rows": [{}] * 1001}])
def test_a_wrong_body_or_too_many_rows_is_422(api, body):
    response = api.post(PATH, json=body, headers={"X-Webhook-Key": KEY})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_1000_rows_are_accepted(api):
    assert post(api, [row(status="ON TIME")] * 1000).status_code == 200


# --- a cancellation ---


def test_a_cancelled_flight_opens_cases_marks_the_block_and_sends_one_job(api, db, sqs, suppliers):
    book(db)

    response = post(api, [row(), row(number="500", status="ON TIME"), {"CHFLTN": ""}])

    assert response.status_code == 200
    assert response.json() == {
        "rows": 3,
        "skipped": 1,
        "flights": 2,
        "accepted": 1,
        "duplicate": 0,
        "ignored": 0,
        "conflicts": 0,
        "delayed_2h": 0,
    }
    assert counts(db) == (1, 1, 0)  # the notification comes later, with the offers of agent-service
    assert db.execute("SELECT type, source FROM disruption").fetchone() == ("CANCELLED", "FEED")
    assert db.execute("SELECT status FROM case_").fetchone() == ("OPEN",)
    assert db.execute("SELECT status FROM segment").fetchone() == ("cancelled",)
    assert suppliers.calls == [
        {"flight_number": "123", "direction": "D", "scheduled_time": "2026-12-08T13:30:00Z"}
    ]
    assert job_count(sqs) == 1


def test_a_cancelled_flight_without_bookings_still_blocks_its_seats(api, db, sqs, suppliers):
    # Otherwise it could be offered to another traveler as an alternative.
    response = post(api, [row()])

    assert response.json()["ignored"] == 1
    assert len(suppliers.calls) == 1
    assert counts(db) == (0, 0, 0)
    assert job_count(sqs) == 0


def test_a_flight_with_no_seat_block_is_not_an_error(api, db, suppliers):
    book(db)
    suppliers.answer = httpx2.Response(200, json={"status": "no_block"})

    assert post(api, [row()]).status_code == 200


# --- order: record, then mark every block, then send ---


def test_all_blocks_are_marked_after_recording_and_before_any_job(
    api, db, database_url, test_schema, sqs, suppliers
):
    book(db)
    book(db, number="124")
    seen = []

    def look():
        with new_connection(database_url, test_schema) as other:
            seen.append((count_rows(other, "disruption"), job_count(sqs)))

    suppliers.on_call = look

    post(api, [row(), row(number="124")])

    assert seen == [(2, 0), (2, 0)]  # both disruptions committed, no job yet
    assert job_count(sqs) == 2


@pytest.mark.parametrize(
    "answer",
    [None, httpx2.Response(500), httpx2.Response(200, text="oops"), httpx2.Response(200, json={"status": "?"})],
)
def test_if_marking_fails_no_job_is_sent_and_the_next_request_completes(api, db, sqs, suppliers, answer):
    book(db)
    if answer is None:
        suppliers.down = True
    else:
        good, suppliers.answer = suppliers.answer, answer

    failed = post(api, [row()])

    assert failed.status_code == 502
    assert failed.json()["error"]["code"] == "bad_gateway"
    assert job_count(sqs) == 0
    assert counts(db) == (1, 1, 0)

    suppliers.down = False
    suppliers.answer = httpx2.Response(200, json={"status": "cancelled"})
    again = post(api, [row()])

    assert again.status_code == 200
    assert again.json()["duplicate"] == 1
    assert job_count(sqs) == 1
    assert counts(db) == (1, 1, 0)


def test_if_the_queue_fails_the_answer_is_502_and_the_next_request_sends(api, db, sqs):
    book(db)
    app.dependency_overrides[get_sqs] = broken_sqs

    assert post(api, [row()]).status_code == 502

    queue.clear_queue_url_cache()
    app.dependency_overrides[get_sqs] = lambda: sqs
    assert post(api, [row()]).status_code == 200
    assert job_count(sqs) == 1


# --- the same feed twice ---


def test_the_same_feed_twice_changes_nothing(api, db, sqs):
    book(db)
    book(db, number="124")
    rows = [row(), row(number="124"), row(number="124", status="ON TIME")]

    post(api, rows)
    first = counts(db)
    again = post(api, rows)

    assert again.json()["accepted"] == 0
    assert again.json()["duplicate"] == 2
    assert counts(db) == first == (2, 2, 1)
    assert job_count(sqs) == 1


def test_the_airline_webhook_then_the_feed_is_one_disruption(api, db, sqs):
    book(db)

    assert airline_webhook(api).status_code == 202
    assert post(api, [row()]).json()["duplicate"] == 1

    assert counts(db) == (1, 1, 0)
    assert job_count(sqs) == 1


def test_the_feed_then_the_airline_webhook_is_one_disruption(api, db, sqs):
    book(db)

    post(api, [row()])
    response = airline_webhook(api)

    assert (response.status_code, response.json()) == (200, {"status": "duplicate"})
    assert counts(db) == (1, 1, 0)
    assert job_count(sqs) == 1


# --- conflict ---


def test_a_conflict_gives_contact_cases_with_a_notification_and_no_job(api, db, sqs, suppliers):
    flight_id = book(db)
    add_booking_on_flight(db, flight_id=flight_id)

    response = post(api, CONFLICT_ROWS)

    assert response.status_code == 200
    assert (response.json()["accepted"], response.json()["conflicts"]) == (1, 1)
    assert counts(db) == (1, 2, 2)
    assert db.execute("SELECT type FROM disruption").fetchone() == ("CONFLICT",)
    assert db.execute("SELECT DISTINCT status, token FROM case_").fetchall() == [("CONTACT", None)]
    # We do not know that the flight is cancelled, so the legs are not touched.
    assert db.execute("SELECT DISTINCT status FROM segment").fetchall() == [("confirmed",)]
    bodies = [body for (body,) in db.execute("SELECT body FROM notification")]
    assert bodies == [
        "We received conflicting reports about your flight 123, Ben Gurion to TLV, "
        "2026-12-08 15:30 (Israel time).\nPlease contact an Issta representative."
    ] * 2
    assert len(suppliers.calls) == 1  # a doubtful flight is never offered as an alternative
    assert job_count(sqs) == 0


@pytest.mark.parametrize("later", [CONFLICT_ROWS, [row()]])
def test_a_conflict_stays_final_on_later_feeds(api, db, sqs, later):
    book(db)
    post(api, CONFLICT_ROWS)

    response = post(api, later)

    assert response.json()["duplicate"] == 1
    assert counts(db) == (1, 1, 1)
    assert job_count(sqs) == 0


def test_the_airline_webhook_after_a_conflict_sends_no_job(api, db, sqs):
    book(db)
    post(api, CONFLICT_ROWS)

    response = airline_webhook(api)

    assert (response.status_code, response.json()) == (200, {"status": "duplicate"})
    assert counts(db) == (1, 1, 1)
    assert job_count(sqs) == 0


# --- delays ---


def test_a_delay_of_2h_is_stored_without_a_job(api, db, sqs, suppliers):
    book(db)

    response = post(api, [row(status="DELAYED", updated="2026-12-08T17:30:00")])

    assert response.json()["delayed_2h"] == 1
    assert counts(db) == (1, 1, 1)
    assert db.execute("SELECT type FROM disruption").fetchone() == ("DELAY_2H",)
    assert db.execute("SELECT status FROM case_").fetchone() == ("INFORMED",)
    assert suppliers.calls == []
    assert job_count(sqs) == 0


def test_a_delay_under_two_hours_is_not_counted(api, db):
    assert post(api, [row(status="DELAYED", updated="2026-12-08T17:29:00")]).json()["delayed_2h"] == 0


# --- logs ---


def test_the_logs_have_no_key_and_no_traveler_data(api, db, sqs, suppliers, caplog):
    book(db)
    caplog.set_level(logging.DEBUG)

    post(api, [row()], key="wrong-key-0123456789")
    suppliers.down = True
    post(api, [row()])
    suppliers.down = False
    app.dependency_overrides[get_sqs] = broken_sqs
    post(api, CONFLICT_ROWS + [row(number="124")])
    post(api, [row()])

    assert "flight-status" in caplog.text  # something was logged, so the check below means something
    for secret in (KEY, "wrong-key", "Test Traveler", "traveler@example.com"):
        assert secret not in caplog.text
