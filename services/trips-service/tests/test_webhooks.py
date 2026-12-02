"""Tests for POST /webhooks/airline.

The 401 tests need no database: the key is checked before the connection is opened.
Every other test uses the `api` fixture, which points the route at the temporary test schema.
"""

import json
import logging
from datetime import datetime, timezone

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from app import queue
from app.config import get_settings
from app.main import app
from app.webhooks import get_db, get_sqs
from tests.helpers import add_flight_with_booking, add_flight_without_booking, count_rows, new_connection

# The same value as tests/conftest.py (the test environment sets it).
KEY = "test-webhook-key-0123456789"
WRONG_KEY = "test-webhook-key-0123456780"  # same length, last character changed
PATH = "/webhooks/airline"
ERROR_KEYS = {"code", "message", "details", "request_id"}
FLIGHT_TIME = datetime(2026, 12, 8, 13, 30, tzinfo=timezone.utc)


@pytest.fixture
def client():
    # No database override: used only for requests that stop at the key check.
    return TestClient(app)


@pytest.fixture(autouse=True)
def empty_queue_url_cache():
    # The queue URL is cached per process. Each test starts with an empty cache.
    queue.clear_queue_url_cache()
    yield
    queue.clear_queue_url_cache()


@pytest.fixture
def sqs():
    # The fake queue for one test. No endpoint: moto intercepts this client.
    with mock_aws():
        yield boto3.client("sqs", region_name="us-east-1")


@pytest.fixture
def api(db, database_url, test_schema, sqs):
    # Every request gets its own connection on the test schema, closed after the answer.
    # The db fixture has already emptied the tables. The queue is the moto fake.
    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_sqs] = lambda: sqs
    yield TestClient(app)
    app.dependency_overrides.clear()


def broken_sqs():
    # A real client on 127.0.0.1:1, where nothing listens: every call is refused at once.
    return boto3.client(
        "sqs",
        region_name="us-east-1",
        endpoint_url="http://127.0.0.1:1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
        config=queue.CLIENT_CONFIG,
    )


def queued_jobs(sqs) -> list[dict]:
    # Reads the messages without deleting them. Returns the decoded JSON bodies.
    url = queue.queue_url(sqs, get_settings())
    messages = sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10).get("Messages", [])
    return [json.loads(message["Body"]) for message in messages]


def stored_job_sent_at(database_url, test_schema) -> list:
    # job_sent_at of every disruption, read from a second connection (only committed values).
    with new_connection(database_url, test_schema) as other:
        return [row[0] for row in other.execute("SELECT job_sent_at FROM disruption").fetchall()]


def good_body(**changes) -> dict:
    body = {
        "type": "CNL",
        "flight_number": "6H123",
        "direction": "D",
        "scheduled_time": "2026-12-08T13:30:00Z",
        "notice_at": "2026-12-02T10:00:00Z",
    }
    body.update(changes)
    return body


def post(http, body=None, key=None, raw=None):
    headers = {} if key is None else {"X-Webhook-Key": key}
    if raw is not None:
        return http.post(PATH, content=raw, headers={**headers, "Content-Type": "application/json"})
    return http.post(PATH, json=body, headers=headers)


# Key and body checks (no database needed for the 401 tests)


def test_no_key_gets_401_with_error_shape(client):
    response = post(client, good_body())

    assert response.status_code == 401
    error = response.json()["error"]
    assert set(error) == ERROR_KEYS
    assert error["code"] == "unauthorized"
    assert error["message"] == "Missing or wrong webhook key"
    assert error["request_id"]


def test_wrong_key_of_the_same_length_gets_401(client):
    response = post(client, good_body(), key=WRONG_KEY)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


@pytest.mark.parametrize("wrong", ["", "short", KEY + "-extra-part", ("é" * 20).encode("utf-8")])
def test_wrong_key_of_any_length_gets_401_not_an_error(client, wrong):
    # compare_digest handles every length safely: a 401, never a 500.
    # A non-ASCII value is sent as raw bytes: httpx sends text headers as ASCII only.
    response = post(client, good_body(), key=wrong)

    assert response.status_code == 401


def test_wrong_key_with_a_body_that_breaks_the_model_gets_401(client):
    # Valid JSON that breaks the model: the key is checked first, so 401, not 422.
    response = post(client, good_body(type="DLY"), key=WRONG_KEY)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


@pytest.mark.parametrize(
    "changes",
    [
        {"scheduled_time": "2026-12-08T13:30:00"},  # naive: no timezone
        {"notice_at": "2026-12-02T10:00:00"},  # naive: no timezone
        {"scheduled_time": "2026-12-08T15:30:00+02:00"},  # not UTC
        {"notice_at": "2026-12-02T12:00:00+02:00"},  # not UTC
        {"type": "DLY"},  # only CNL is known
        {"direction": "X"},  # only D or A
        {"flight_number": ""},  # empty
        {"surprise": "extra field"},  # extra fields are refused
        {"notice_at": None},  # null is refused (a missing field is tested below)
    ],
)
def test_bad_body_with_correct_key_gets_422(api, changes):
    response = post(api, good_body(**changes), key=KEY)

    assert response.status_code == 422
    error = response.json()["error"]
    assert set(error) == ERROR_KEYS
    assert error["code"] == "validation_error"


def test_missing_field_with_correct_key_gets_422(api):
    body = good_body()
    del body["notice_at"]

    response = post(api, body, key=KEY)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_malformed_json_gets_422_before_the_key_check(api):
    # Documents FastAPI's order: JSON that does not parse is refused before our key check.
    # It leaks nothing (no key is compared, no value is shown), so the design stays.
    response = post(api, raw="{not json", key=WRONG_KEY)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


# The three answers of the contract (the database is used)


def test_flight_with_a_booking_gets_202_accepted(api, db):
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)

    response = post(api, good_body(), key=KEY)

    assert response.status_code == 202
    assert response.json() == {"status": "accepted"}
    assert count_rows(db, "disruption") == 1


def test_same_webhook_again_gets_200_duplicate_and_no_new_row(api, db):
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)
    post(api, good_body(), key=KEY)

    response = post(api, good_body(), key=KEY)

    assert response.status_code == 200
    assert response.json() == {"status": "duplicate"}
    assert count_rows(db, "disruption") == 1


def test_unknown_flight_gets_200_ignored(api, db):
    response = post(api, good_body(), key=KEY)

    assert response.status_code == 200
    assert response.json() == {"status": "ignored"}
    assert count_rows(db, "disruption") == 0


def test_flight_without_bookings_gets_200_ignored(api, db):
    add_flight_without_booking(db, scheduled_time=FLIGHT_TIME)

    response = post(api, good_body(), key=KEY)

    assert response.status_code == 200
    assert response.json() == {"status": "ignored"}
    assert count_rows(db, "disruption") == 0


def test_the_row_is_visible_to_another_connection_after_the_202(api, db, database_url, test_schema):
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)

    response = post(api, good_body(), key=KEY)
    assert response.status_code == 202

    # Read from a new connection, with no help from the test connection.
    with new_connection(database_url, test_schema) as other:
        assert count_rows(other, "disruption") == 1


def test_key_never_appears_in_a_response_or_a_log(api, db, caplog):
    caplog.set_level(logging.DEBUG)
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)

    responses = [
        post(api, good_body()),  # no key
        post(api, good_body(), key=WRONG_KEY),  # wrong key
        post(api, good_body(type="DLY"), key=KEY),  # right key, bad body
        post(api, good_body(), key=KEY),  # right key, good body
    ]

    for response in responses:
        assert KEY not in response.text
    assert KEY not in caplog.text


def test_new_notice_sends_one_job_and_sets_job_sent_at(api, db, sqs, database_url, test_schema):
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)

    response = post(api, good_body(), key=KEY)

    assert response.status_code == 202
    assert len(queued_jobs(sqs)) == 1
    assert stored_job_sent_at(database_url, test_schema)[0] is not None  # committed, seen from another connection


def test_same_notice_after_a_successful_send_sends_nothing(api, db, sqs, database_url, test_schema):
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)
    post(api, good_body(), key=KEY)

    response = post(api, good_body(), key=KEY)

    assert response.status_code == 200
    assert response.json() == {"status": "duplicate"}
    assert len(queued_jobs(sqs)) == 1
    assert stored_job_sent_at(database_url, test_schema)[0] is not None


def test_same_notice_after_a_failed_send_sends_the_job_now(api, db, sqs, database_url, test_schema):
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)
    app.dependency_overrides[get_sqs] = broken_sqs
    assert post(api, good_body(), key=KEY).status_code == 502

    app.dependency_overrides[get_sqs] = lambda: sqs  # the queue is back
    response = post(api, good_body(), key=KEY)

    assert response.status_code == 200
    assert response.json() == {"status": "duplicate"}
    assert len(queued_jobs(sqs)) == 1
    assert stored_job_sent_at(database_url, test_schema)[0] is not None


def test_ignored_notice_sends_nothing(api, db, sqs):
    add_flight_without_booking(db, scheduled_time=FLIGHT_TIME)

    response = post(api, good_body(), key=KEY)

    assert response.status_code == 200
    assert response.json() == {"status": "ignored"}
    assert queued_jobs(sqs) == []


def test_failed_send_answers_502_and_keeps_the_disruption_and_its_cases(api, db, database_url, test_schema):
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)  # one booking, so one case
    app.dependency_overrides[get_sqs] = broken_sqs

    response = post(api, good_body(), key=KEY)

    assert response.status_code == 502
    error = response.json()["error"]
    assert set(error) == ERROR_KEYS
    assert error["code"] == "bad_gateway"
    assert error["message"] == "The job queue did not accept the job"
    assert "127.0.0.1" not in response.text  # no queue URL in the answer
    assert KEY not in response.text
    with new_connection(database_url, test_schema) as other:
        assert count_rows(other, "disruption") == 1
        assert count_rows(other, "case_") == 1
    assert stored_job_sent_at(database_url, test_schema) == [None]
