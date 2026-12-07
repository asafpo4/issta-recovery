"""Fixtures shared by the agent-service tests."""

import os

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
    # LangGraph brings LangSmith, which sends run data to the cloud when tracing is switched on by environment
    # variables. A stray one on a developer machine must never send job data out of a test run.
    for name in ("LANGSMITH_TRACING", "LANGSMITH_API_KEY", "LANGSMITH_ENDPOINT", "LANGSMITH_PROJECT",
                 "LANGCHAIN_TRACING_V2", "LANGCHAIN_API_KEY", "LANGCHAIN_ENDPOINT", "LANGCHAIN_PROJECT"):
        monkeypatch.delenv(name, raising=False)
    # Langfuse (step 6.5): tracing must be OFF in every test. Removing the variables is not enough, because
    # Settings also reads the real .env, so the four settings are set to "" (an empty value means "not set").
    # Any other LANGFUSE_* variable (debug, base url, ...) is removed so the SDK cannot pick it up.
    for name in [n for n in os.environ if n.startswith("LANGFUSE_")]:
        monkeypatch.delenv(name, raising=False)
    for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST", "LANGFUSE_TRACING_ENVIRONMENT"):
        monkeypatch.setenv(name, "")
    # RAG and explanation settings (step 7.3): same lesson. The four optional values are set to "" (not set) and
    # the two numbers to their defaults, so a real .env cannot switch RAGFlow, the law file or a timeout on in a test.
    for name in [n for n in os.environ if n.startswith("RAGFLOW_")]:
        monkeypatch.delenv(name, raising=False)
    for name in ("RAGFLOW_URL", "RAGFLOW_API_KEY", "RAGFLOW_DATASET_ID", "LAW_PASSAGES_FILE"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("RAGFLOW_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("EXPLAIN_BUDGET_SECONDS", "15")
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
