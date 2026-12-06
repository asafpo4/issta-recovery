"""Fixtures shared by the agent-service tests."""

import boto3
import pytest
from moto import mock_aws

from app import queue
from app.config import get_settings


@pytest.fixture(autouse=True)
def required_settings_env(monkeypatch):
    # Every required setting is set from the environment for each test, so no test needs a .env file.
    monkeypatch.setenv("APP_ENV", "local")
    # Where suppliers-sim runs. Tests never call it: the HTTP client is tested with a mock transport.
    monkeypatch.setenv("SUPPLIERS_URL", "http://127.0.0.1:8001")
    # Where trips-service runs, and the key agent-service sends to it. Tests never call it for real.
    monkeypatch.setenv("TRIPS_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("INTERNAL_KEY", "test-internal-key-0123456789")
    # The queue settings: the moto address and the queue name. Tests never reach a real queue.
    monkeypatch.setenv("SQS_ENDPOINT_URL", "http://127.0.0.1:5000")
    monkeypatch.setenv("JOBS_QUEUE_NAME", "asaf-issta-jobs")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    # The model settings: the fake model, and no AWS profile. A real .env must not switch on Bedrock in tests.
    monkeypatch.setenv("LLM_MODE", "fake")
    monkeypatch.setenv("BEDROCK_AWS_PROFILE", "")
    # get_settings() and the queue URL are cached. Clear both before and after each test.
    get_settings.cache_clear()
    queue.clear_queue_url_cache()
    yield
    get_settings.cache_clear()
    queue.clear_queue_url_cache()


@pytest.fixture
def sqs():
    # moto's in-process mock does NOT intercept a client that has an endpoint_url,
    # so the client is built without one, inside mock_aws, and passed in.
    with mock_aws():
        yield boto3.client("sqs", region_name="us-east-1")


@pytest.fixture
def settings():
    return get_settings()
