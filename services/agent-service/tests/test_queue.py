import pytest
from botocore.exceptions import ClientError

from app import queue
from app.config import Settings, get_settings


def queue_counts(sqs, settings):
    url = queue.queue_url(sqs, settings)
    attrs = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["All"])["Attributes"]
    return int(attrs["ApproximateNumberOfMessages"]), int(attrs["ApproximateNumberOfMessagesNotVisible"])


def send(sqs, settings, body):
    sqs.send_message(QueueUrl=queue.queue_url(sqs, settings), MessageBody=body)


def test_receive_jobs_returns_body_and_receive_count(sqs, settings):
    send(sqs, settings, '{"a": 1}')

    first = queue.receive_jobs(sqs, settings, wait_seconds=0, visibility_timeout=0)

    assert len(first) == 1
    assert first[0].body == '{"a": 1}'
    assert first[0].receive_count == 1
    # Visibility timeout 0: the message is at once receivable again, and the count goes up.
    second = queue.receive_jobs(sqs, settings, wait_seconds=0, visibility_timeout=0)
    assert second[0].receive_count == 2


def test_receive_jobs_on_an_empty_queue_returns_an_empty_list(sqs, settings):
    assert queue.receive_jobs(sqs, settings, wait_seconds=0, visibility_timeout=0) == []


def test_delete_job_removes_the_message(sqs, settings):
    send(sqs, settings, "x")
    message = queue.receive_jobs(sqs, settings, wait_seconds=0, visibility_timeout=60)[0]
    assert queue_counts(sqs, settings) == (0, 1)

    queue.delete_job(sqs, settings, message)

    assert queue_counts(sqs, settings) == (0, 0)


def test_local_creates_the_queue_if_missing(sqs, settings):
    assert queue.queue_url(sqs, settings).endswith("/asaf-issta-jobs")
    assert "asaf-issta-jobs" in sqs.list_queues()["QueueUrls"][0]


def test_aws_only_looks_the_queue_up_and_never_creates_it(sqs, monkeypatch):
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")
    aws_settings = get_settings()

    with pytest.raises(ClientError):
        queue.queue_url(sqs, aws_settings)

    assert "QueueUrls" not in sqs.list_queues()


def test_aws_finds_an_existing_queue(sqs, monkeypatch):
    sqs.create_queue(QueueName="asaf-issta-jobs")
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")

    assert queue.queue_url(sqs, get_settings()).endswith("/asaf-issta-jobs")


def test_local_client_uses_the_moto_endpoint_and_dummy_keys():
    client = queue.get_sqs_client(get_settings())

    assert client.meta.endpoint_url == "http://127.0.0.1:5000"
    assert client._request_signer._credentials.access_key == queue.LOCAL_DUMMY_KEY


def test_aws_client_has_no_endpoint_override(monkeypatch):
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")
    # Credentials are not needed to build the client, only to call it.
    client = queue.get_sqs_client(get_settings())

    assert "127.0.0.1" not in client.meta.endpoint_url


def test_client_timeouts_are_short_but_longer_than_the_long_poll():
    assert queue.CLIENT_CONFIG.connect_timeout == 2
    assert queue.CLIENT_CONFIG.read_timeout > 5  # the consumer long-polls for 5 seconds
