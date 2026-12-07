"""Queue access for agent-service: receives jobs from SQS (moto on the laptop, real SQS on AWS).

Its own copy of the pattern in trips-service/app/queue.py (no shared package).
This file only talks to SQS. It never parses a message body.
"""

import json
from dataclasses import dataclass

import boto3
from botocore.client import BaseClient
from botocore.config import Config

from app.config import Settings

# Dummy keys for moto. They are passed explicitly, so a local run never reads the real AWS profile.
LOCAL_DUMMY_KEY = "testing"

# Short connect timeout and few retries: a stopped moto server fails in seconds.
# The read timeout is longer than the long poll (5 seconds, see consumer.py), or every
# empty poll would time out. botocore's max_attempts counts RETRIES, so 1 means two tries.
CLIENT_CONFIG = Config(connect_timeout=2, read_timeout=15, retries={"max_attempts": 1})

# The queue URL, looked up once per process. Key: (endpoint, queue name).
_queue_urls: dict[tuple[str | None, str], str] = {}

# A job that has been received this many times is moved to the dead-letter queue. SQS (and moto) move it when it
# would be received once more: the handler ran this many times, and the next receive sends it to the DLQ.
MAX_RECEIVES = 3
DLQ_SUFFIX = "-dlq"


@dataclass(frozen=True)
class QueueMessage:
    receipt_handle: str  # needed to delete the message; never logged
    body: str  # never logged
    receive_count: int  # how many times SQS has handed this message out


def get_sqs_client(settings: Settings) -> BaseClient:
    # Builds the boto3 client only. No network call happens here.
    if settings.app_env == "local":
        # Local: moto on 127.0.0.1, with dummy keys passed in code.
        return boto3.client(
            "sqs",
            region_name=settings.aws_region,
            endpoint_url=settings.sqs_endpoint_url,
            aws_access_key_id=LOCAL_DUMMY_KEY,
            aws_secret_access_key=LOCAL_DUMMY_KEY,
            config=CLIENT_CONFIG,
        )
    # AWS: no endpoint and no keys, so boto3 uses the instance role.
    return boto3.client("sqs", region_name=settings.aws_region, config=CLIENT_CONFIG)


def dead_letter_name(settings: Settings) -> str:
    return settings.jobs_queue_name + DLQ_SUFFIX


def _local_dead_letter_setup(client: BaseClient, settings: Settings, jobs_url: str) -> None:
    # Local only: creates the dead-letter queue and sets the redrive policy on the jobs queue. Both calls are
    # repeated safely (create_queue of an existing queue changes nothing; the policy is set again to the same value).
    # On AWS the queues and the policy are made by hand (M3), and this code never changes them.
    dlq_url = client.create_queue(QueueName=dead_letter_name(settings))["QueueUrl"]
    dlq_arn = client.get_queue_attributes(QueueUrl=dlq_url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    policy = {"deadLetterTargetArn": dlq_arn, "maxReceiveCount": MAX_RECEIVES}
    client.set_queue_attributes(QueueUrl=jobs_url, Attributes={"RedrivePolicy": json.dumps(policy)})


def queue_url(client: BaseClient, settings: Settings) -> str:
    # Returns the URL of the jobs queue. Local creates it if missing (create_queue is idempotent) and sets up the
    # dead-letter queue. AWS only looks it up and never creates a queue or changes one.
    key = (settings.sqs_endpoint_url, settings.jobs_queue_name)
    if key not in _queue_urls:
        if settings.app_env == "local":
            url = client.create_queue(QueueName=settings.jobs_queue_name)["QueueUrl"]
            _local_dead_letter_setup(client, settings, url)
        else:
            url = client.get_queue_url(QueueName=settings.jobs_queue_name)["QueueUrl"]
        _queue_urls[key] = url
    return _queue_urls[key]


def receive_jobs(
    client: BaseClient, settings: Settings, wait_seconds: int, visibility_timeout: int
) -> list[QueueMessage]:
    # One message at most, so the visibility timeout only has to cover one handler.
    # wait_seconds is the long poll: SQS holds the call open until a message arrives or time is up.
    response = client.receive_message(
        QueueUrl=queue_url(client, settings),
        MaxNumberOfMessages=1,
        WaitTimeSeconds=wait_seconds,
        VisibilityTimeout=visibility_timeout,
        AttributeNames=["ApproximateReceiveCount"],
    )
    return [
        QueueMessage(
            receipt_handle=raw["ReceiptHandle"],
            body=raw["Body"],
            receive_count=int(raw["Attributes"]["ApproximateReceiveCount"]),
        )
        for raw in response.get("Messages", [])
    ]


def delete_job(client: BaseClient, settings: Settings, message: QueueMessage) -> None:
    # Removes the message for good. Called only after the handler has returned.
    client.delete_message(QueueUrl=queue_url(client, settings), ReceiptHandle=message.receipt_handle)


def clear_queue_url_cache() -> None:
    # Called by the consumer after a queue error, so the next try looks the queue up (local: creates it) again.
    # Also used by the tests, which create a new moto queue for each test.
    _queue_urls.clear()
