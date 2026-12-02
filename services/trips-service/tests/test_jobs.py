"""Tests for app/jobs.py: the job of one disruption, read from the database and sent to the queue.

The queue is moto (mock_aws) for the good cases. The failing case uses a real client on
127.0.0.1:1, where nothing listens, so the connection is refused at once.
"""

import json
from datetime import datetime, timezone

import boto3
import pytest
from moto import mock_aws
from psycopg.pq import TransactionStatus

from app import queue
from app.config import Settings
from app.disruptions import record_disruption
from app.jobs import JobSendError, build_job, send_disruption_job
from tests.helpers import add_booking_on_flight, add_flight_with_booking, add_segment, new_connection

FLIGHT_TIME = datetime(2026, 12, 8, 13, 30, tzinfo=timezone.utc)
BACK_TIME = datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc)
NOTICE = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def empty_url_cache():
    queue.clear_queue_url_cache()
    yield
    queue.clear_queue_url_cache()


@pytest.fixture
def settings(monkeypatch, tmp_path) -> Settings:
    # Built from the environment only: a real .env file is never read.
    monkeypatch.setitem(Settings.model_config, "env_file", tmp_path / "no-such.env")
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pw@127.0.0.1:5432/db")
    monkeypatch.setenv("SUPPLIERS_URL", "http://127.0.0.1:8001")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "http://127.0.0.1:5000")
    monkeypatch.setenv("JOBS_QUEUE_NAME", "asaf-issta-jobs")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    return Settings()


@pytest.fixture
def sqs():
    # A client built inside mock_aws WITHOUT an endpoint: moto intercepts it.
    with mock_aws():
        yield boto3.client("sqs", region_name="us-east-1")


@pytest.fixture
def failing_sqs():
    # A real client on 127.0.0.1:1: nothing listens there, so every call fails at once.
    return boto3.client(
        "sqs",
        region_name="us-east-1",
        endpoint_url="http://127.0.0.1:1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
        config=queue.CLIENT_CONFIG,
    )


def queued_jobs(sqs, settings) -> list[dict]:
    # Reads the messages without deleting them. Returns the decoded JSON bodies.
    url = queue.queue_url(sqs, settings)
    messages = sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10).get("Messages", [])
    return [json.loads(message["Body"]) for message in messages]


def job_sent_at(database_url, test_schema, disruption_id):
    # Read from a second connection, so the test sees only what was really committed.
    with new_connection(database_url, test_schema) as other:
        return other.execute("SELECT job_sent_at FROM disruption WHERE id = %s", (disruption_id,)).fetchone()[0]


def cancel(db, flight_number="6H123", direction="D", scheduled_time=FLIGHT_TIME):
    return record_disruption(
        db, flight_number=flight_number, direction=direction, scheduled_time=scheduled_time, notice_at=NOTICE
    )


def test_new_disruption_sends_one_job_and_sets_job_sent_at(db, sqs, settings, database_url, test_schema):
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)
    result = cancel(db)

    send_disruption_job(db, sqs, settings, result.disruption_id)

    assert len(queued_jobs(sqs, settings)) == 1
    assert job_sent_at(database_url, test_schema, result.disruption_id) is not None


def test_job_body_is_the_snapshot_of_the_flight_and_its_cases(db, sqs, settings):
    # The db fixture restarts the ids at 1: disruption 1, case 1, booking 1.
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)
    result = cancel(db)

    send_disruption_job(db, sqs, settings, result.disruption_id)

    assert queued_jobs(sqs, settings) == [
        {
            "version": 1,
            "type": "CANCELLED",
            "disruption_id": 1,
            "flight": {
                "flight_number": "6H123",
                "direction": "D",
                "airport_code": "TLV",
                "scheduled_time": "2026-12-08T13:30:00Z",
            },
            "notice_at": "2026-12-02T10:00:00Z",
            "cases": [
                {
                    "case_id": 1,
                    "status": "OPEN",
                    "booking_id": 1,
                    "passenger_count": 2,
                    "package_price": "500.00",
                    "leg": "outbound",
                }
            ],
        }
    ]


def test_contact_case_is_in_the_second_job_with_status_contact(db, sqs, settings):
    # Booking 1 has its return on BACK_TIME and its outbound on FLIGHT_TIME. Booking 2 has only FLIGHT_TIME.
    add_flight_with_booking(db, flight_number="6H999", direction="A", leg="return", scheduled_time=BACK_TIME)
    out_flight = add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)
    add_segment(db, booking_id=1, flight_id=out_flight, leg="outbound")

    first = cancel(db)
    send_disruption_job(db, sqs, settings, first.disruption_id)
    second = cancel(db, flight_number="6H999", direction="A", scheduled_time=BACK_TIME)
    send_disruption_job(db, sqs, settings, second.disruption_id)

    jobs = {job["disruption_id"]: job for job in queued_jobs(sqs, settings)}
    assert [(case["booking_id"], case["status"], case["leg"]) for case in jobs[second.disruption_id]["cases"]] == [
        (1, "CONTACT", "return")
    ]


def test_build_job_leaves_the_connection_idle(db):
    # The reads run in their own transaction, so the UPDATE that follows is a real commit.
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)
    result = cancel(db)

    build_job(db, result.disruption_id)

    assert db.info.transaction_status == TransactionStatus.IDLE


def test_failed_send_raises_job_send_error_and_leaves_job_sent_at_null(db, failing_sqs, settings, database_url, test_schema):
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)
    result = cancel(db)

    with pytest.raises(JobSendError) as error:
        send_disruption_job(db, failing_sqs, settings, result.disruption_id)

    assert "127.0.0.1" not in str(error.value)  # the message never carries the queue URL
    assert job_sent_at(database_url, test_schema, result.disruption_id) is None


def test_refuses_to_run_inside_an_open_transaction(db, sqs, settings):
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)
    result = cancel(db)
    db.execute("SELECT 1")  # opens a transaction and leaves it open

    with pytest.raises(RuntimeError):
        send_disruption_job(db, sqs, settings, result.disruption_id)
    db.rollback()
    assert queued_jobs(sqs, settings) == []
