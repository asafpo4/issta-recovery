"""Queue access for trips-service: sends jobs to SQS (moto on the laptop, real SQS on AWS)."""

import json
from typing import Any

import boto3
from botocore.client import BaseClient
from botocore.config import Config

from app.config import Settings

# Dummy keys for moto. They are passed explicitly, so a local run never reads the real AWS profile.
LOCAL_DUMMY_KEY = "testing"

# Short timeouts and few retries: a stopped moto server fails in seconds, not in a minute.
# botocore's max_attempts counts RETRIES, so 1 means two tries in total.
CLIENT_CONFIG = Config(connect_timeout=2, read_timeout=5, retries={"max_attempts": 1})

# The queue URL, looked up once per process. Key: (endpoint, queue name).
_queue_urls: dict[tuple[str | None, str], str] = {}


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


def queue_url(client: BaseClient, settings: Settings) -> str:
    # Returns the URL of the jobs queue. Local creates it if missing (create_queue is idempotent).
    # AWS only looks it up and never creates a queue.
    key = (settings.sqs_endpoint_url, settings.jobs_queue_name)
    if key not in _queue_urls:
        if settings.app_env == "local":
            url = client.create_queue(QueueName=settings.jobs_queue_name)["QueueUrl"]
        else:
            url = client.get_queue_url(QueueName=settings.jobs_queue_name)["QueueUrl"]
        _queue_urls[key] = url
    return _queue_urls[key]


def send_job(client: BaseClient, job: dict[str, Any], settings: Settings) -> str:
    # Sends one job as JSON. Returns the SQS message id. Raises TypeError if the job is not JSON.
    body = json.dumps(job)
    response = client.send_message(QueueUrl=queue_url(client, settings), MessageBody=body)
    return response["MessageId"]


def clear_queue_url_cache() -> None:
    # Used by the tests, which create a new moto queue for each test.
    _queue_urls.clear()
