"""Tests for app/queue.py. The queue is moto's in-process fake (mock_aws): no Docker, no network."""

import json

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from app import queue
from app.config import Settings

LOCAL_ENDPOINT = "http://127.0.0.1:5000"
QUEUE_NAME = "asaf-issta-jobs"


@pytest.fixture(autouse=True)
def empty_url_cache():
    # The queue URL is cached per process. Each test starts with an empty cache.
    queue.clear_queue_url_cache()
    yield
    queue.clear_queue_url_cache()


@pytest.fixture
def settings_for(monkeypatch, tmp_path):
    # Build Settings from the environment only (a missing .env file is never read).
    monkeypatch.setitem(Settings.model_config, "env_file", tmp_path / "no-such.env")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pw@127.0.0.1:5432/db")
    monkeypatch.setenv("SUPPLIERS_URL", "http://127.0.0.1:8001")
    monkeypatch.setenv("JOBS_QUEUE_NAME", QUEUE_NAME)
    monkeypatch.setenv("AWS_REGION", "us-east-1")

    def make(app_env: str, endpoint: str | None) -> Settings:
        monkeypatch.setenv("APP_ENV", app_env)
        monkeypatch.setenv("SQS_ENDPOINT_URL", endpoint or "")
        return Settings()

    return make


@pytest.fixture
def sqs_client():
    # A client built inside mock_aws WITHOUT an endpoint: moto only intercepts the default
    # AWS host. Dummy keys are passed, so no real profile is used even in tests.
    with mock_aws():
        yield boto3.client(
            "sqs",
            region_name="us-east-1",
            aws_access_key_id="testing",
            aws_secret_access_key="testing",
        )


# get_sqs_client: the settings decide the endpoint, the keys and the timeouts. No network call.


def test_get_sqs_client_local_points_at_moto(settings_for):
    client = queue.get_sqs_client(settings_for("local", LOCAL_ENDPOINT))

    assert client.meta.endpoint_url == LOCAL_ENDPOINT


def test_get_sqs_client_local_uses_dummy_keys(settings_for):
    client = queue.get_sqs_client(settings_for("local", LOCAL_ENDPOINT))

    # Private attribute of botocore, read only in this test to prove the keys are the dummy ones.
    assert client._request_signer._credentials.access_key == "testing"


def test_get_sqs_client_has_short_timeouts_and_few_retries(settings_for):
    client = queue.get_sqs_client(settings_for("local", LOCAL_ENDPOINT))

    assert client.meta.config.connect_timeout == 2
    assert client.meta.config.read_timeout == 5
    # botocore stores the total number of tries: one try, one retry, so two in total.
    assert client.meta.config.retries["total_max_attempts"] == 2


def test_get_sqs_client_aws_has_no_endpoint(settings_for):
    client = queue.get_sqs_client(settings_for("aws", None))

    assert client.meta.endpoint_url == "https://sqs.us-east-1.amazonaws.com"


# queue_url: local creates the queue (idempotent), AWS only looks it up, the URL is cached.


def test_queue_url_local_creates_the_queue_once(sqs_client, settings_for):
    settings = settings_for("local", LOCAL_ENDPOINT)

    first = queue.queue_url(sqs_client, settings)
    queue.clear_queue_url_cache()
    second = queue.queue_url(sqs_client, settings)

    assert first == second
    assert len(sqs_client.list_queues()["QueueUrls"]) == 1


def test_queue_url_is_cached_in_memory(sqs_client, settings_for):
    settings = settings_for("local", LOCAL_ENDPOINT)
    url = queue.queue_url(sqs_client, settings)
    sqs_client.delete_queue(QueueUrl=url)

    # The cached URL is returned with no AWS call, so the deleted queue does not matter.
    assert queue.queue_url(sqs_client, settings) == url


def test_queue_url_aws_finds_an_existing_queue(sqs_client, settings_for):
    created = sqs_client.create_queue(QueueName=QUEUE_NAME)["QueueUrl"]

    assert queue.queue_url(sqs_client, settings_for("aws", None)) == created


def test_queue_url_aws_never_creates_a_queue(sqs_client, settings_for):
    with pytest.raises(ClientError):
        queue.queue_url(sqs_client, settings_for("aws", None))

    assert sqs_client.list_queues().get("QueueUrls", []) == []


# send_job: sends any JSON dict to the queue and returns the message id.


def test_send_job_puts_the_json_on_the_queue(sqs_client, settings_for):
    settings = settings_for("local", LOCAL_ENDPOINT)
    job = {"kind": "test", "number": 1}

    message_id = queue.send_job(sqs_client, job, settings)

    url = queue.queue_url(sqs_client, settings)
    received = sqs_client.receive_message(QueueUrl=url, MaxNumberOfMessages=1)["Messages"][0]
    assert received["MessageId"] == message_id
    assert json.loads(received["Body"]) == job


def test_send_job_rejects_a_value_that_is_not_json(sqs_client, settings_for):
    with pytest.raises(TypeError):
        queue.send_job(sqs_client, {"when": object()}, settings_for("local", LOCAL_ENDPOINT))
