"""PR 10.4: a job that keeps failing goes to the dead-letter queue (moto). Queue changes only under APP_ENV=local."""

import json

import pytest
from botocore.exceptions import ClientError

from app import queue
from app.config import get_settings
from app.consumer import poll_once
from helpers import job_body

DLQ = "asaf-issta-jobs-dlq"


def dlq_url(sqs):
    return sqs.get_queue_url(QueueName=DLQ)["QueueUrl"]


def dlq_count(sqs):
    return len(sqs.receive_message(QueueUrl=dlq_url(sqs), MaxNumberOfMessages=10).get("Messages", []))


def failing(job):
    raise RuntimeError("always fails")


def test_a_job_that_always_fails_is_in_the_dlq_after_3_receives(sqs, settings):
    calls = []
    queue.queue_url(sqs, settings)  # creates the queues and the redrive policy
    sqs.send_message(QueueUrl=queue.queue_url(sqs, settings), MessageBody=job_body())

    def handler(job):
        calls.append(job)
        raise RuntimeError("always fails")

    for _ in range(3):  # visibility 0: the message is at once visible again
        assert poll_once(sqs, settings, handler, wait_seconds=0, visibility_timeout=0) == 1
    assert len(calls) == 3 and dlq_count(sqs) == 0

    # The next receive does not give the job to the handler: SQS moves it to the dead-letter queue.
    assert poll_once(sqs, settings, handler, wait_seconds=0, visibility_timeout=0) == 0
    assert len(calls) == 3
    assert dlq_count(sqs) == 1


def test_a_good_job_is_never_in_the_dlq(sqs, settings):
    queue.queue_url(sqs, settings)
    sqs.send_message(QueueUrl=queue.queue_url(sqs, settings), MessageBody=job_body())

    assert poll_once(sqs, settings, lambda job: None, wait_seconds=0, visibility_timeout=0) == 1
    assert poll_once(sqs, settings, lambda job: None, wait_seconds=0, visibility_timeout=0) == 0
    assert dlq_count(sqs) == 0


def test_the_redrive_policy_is_set_on_the_queue_by_the_local_setup(sqs, settings):
    queue.queue_url(sqs, settings)

    url = queue.queue_url(sqs, settings)
    policy = json.loads(sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["RedrivePolicy"])["Attributes"]["RedrivePolicy"])

    assert policy["maxReceiveCount"] == 3
    assert policy["deadLetterTargetArn"].endswith(":" + DLQ)


def test_an_existing_local_queue_without_a_redrive_policy_gets_one(sqs, settings):
    sqs.create_queue(QueueName="asaf-issta-jobs")  # made before this step: no policy

    url = queue.queue_url(sqs, settings)

    attrs = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["RedrivePolicy"])["Attributes"]
    assert "RedrivePolicy" in attrs and sqs.get_queue_url(QueueName=DLQ)


def test_aws_never_creates_the_dlq_or_sets_a_policy(sqs, monkeypatch):
    sqs.create_queue(QueueName="asaf-issta-jobs")
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")
    aws_settings = get_settings()

    url = queue.queue_url(sqs, aws_settings)

    assert "RedrivePolicy" not in sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["All"])["Attributes"]
    with pytest.raises(ClientError):
        sqs.get_queue_url(QueueName=DLQ)
