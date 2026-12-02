"""Fixtures for the tests that need a real Postgres."""

import os
import uuid

import psycopg
import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient
from psycopg import sql

import app.airline
import app.db
import app.holds
import app.seats
from app.config import SERVICE_DIR, Settings, get_settings
from app.db import init_schema
from app.main import app as fastapi_app
from helpers import TRIPS_WEBHOOK_URL, WEBHOOK_KEY

TABLES = ["seat_hold", "seat_block"]


@pytest.fixture(scope="session")
def database_url():
    # CI: the job sets DATABASE_URL. Laptop: it is read from the service .env file.
    url = os.environ.get("DATABASE_URL") or dotenv_values(SERVICE_DIR / ".env").get("DATABASE_URL")
    if not url:
        pytest.fail("DATABASE_URL not found: set it in the environment or in services/suppliers-sim/.env")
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


@pytest.fixture
def client(monkeypatch, tmp_path, database_url, test_schema, db):
    # Settings from the environment only, never from a real .env on the laptop.
    get_settings.cache_clear()
    monkeypatch.setitem(Settings.model_config, "env_file", tmp_path / "no-such.env")
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("TRIPS_WEBHOOK_URL", TRIPS_WEBHOOK_URL)
    monkeypatch.setenv("WEBHOOK_KEY", WEBHOOK_KEY)
    # The service writes to the temporary test schema, never to the real "suppliers" schema.
    monkeypatch.setattr(app.seats, "connect", lambda: app.db.connect(test_schema))
    monkeypatch.setattr(app.holds, "connect", lambda: app.db.connect(test_schema))
    monkeypatch.setattr(app.airline, "connect", lambda: app.db.connect(test_schema))
    yield TestClient(fastapi_app)
    get_settings.cache_clear()
