"""Fixtures for the tests that need a real Postgres."""

import os
import uuid

import psycopg
import pytest
from dotenv import dotenv_values
from psycopg import sql

from app.config import SERVICE_DIR, get_settings
from app.db import init_schema

TABLES = ["notification", "offer", "case_", "disruption", "segment", "booking", "flight"]


@pytest.fixture(autouse=True)
def required_settings_env(monkeypatch):
    # Every required setting is set from the environment for each test, so no test needs a .env file.
    # DATABASE_URL is NOT set here: CI sets it in the job, and locally it comes from .env.
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("SUPPLIERS_URL", "http://127.0.0.1:8001")
    # The queue settings: the moto address and the queue name. Tests never reach a real queue.
    monkeypatch.setenv("SQS_ENDPOINT_URL", "http://127.0.0.1:5000")
    monkeypatch.setenv("JOBS_QUEUE_NAME", "asaf-issta-jobs")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    # The webhook key is required too. A 16+ character test value, never a real key.
    monkeypatch.setenv("WEBHOOK_KEY", "test-webhook-key-0123456789")
    # The internal key (agent-service to trips-service) and the base of the offer links.
    monkeypatch.setenv("INTERNAL_KEY", "test-internal-key-0123456789")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://127.0.0.1:8000")
    # get_settings() is cached. Clear it before and after each test, so no test sees the settings of another.
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(scope="session")
def database_url():
    # CI: the job sets DATABASE_URL. Laptop: it is read from the service .env file.
    url = os.environ.get("DATABASE_URL") or dotenv_values(SERVICE_DIR / ".env").get("DATABASE_URL")
    if not url:
        pytest.fail("DATABASE_URL not found: set it in the environment or in services/trips-service/.env")
    return url


@pytest.fixture(scope="session")
def test_schema(database_url):
    # One temporary schema for the whole test run. It is dropped at the end,
    # so the real "trips" schema is never touched.
    name = f"test_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(database_url) as conn:
        init_schema(conn, name)
    yield name
    with psycopg.connect(database_url) as conn:
        conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))


@pytest.fixture
def db(database_url, test_schema):
    # A connection on the temporary schema, with empty tables at the start of each test.
    with psycopg.connect(database_url) as conn:
        conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(test_schema)))
        conn.execute("TRUNCATE " + ", ".join(TABLES) + " RESTART IDENTITY CASCADE")
        conn.commit()
        yield conn
