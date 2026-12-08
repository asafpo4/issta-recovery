"""PR 14.2: the email settings, the email_delivery table and the one-time skip of old notifications."""

import uuid

import psycopg
import pytest
from psycopg import sql

from app.config import Settings, get_settings
from app.db import init_schema
from tests.helpers import add_case, new_connection

ADDRESS = "traveler@example.com"
INSERT_NOTIFICATION = "INSERT INTO notification (case_id, channel, body) VALUES (%s, 'email', %s) RETURNING id"


@pytest.fixture
def no_env_file(monkeypatch, tmp_path):
    # The settings tests decide every value themselves: never the laptop's .env.
    monkeypatch.setitem(Settings.model_config, "env_file", tmp_path / "no-such.env")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pw@127.0.0.1:5432/db")


def aws(monkeypatch):
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")


def test_email_defaults_to_store(monkeypatch, no_env_file):
    monkeypatch.delenv("EMAIL_MODE")
    monkeypatch.delenv("EMAIL_INTERVAL_SECONDS")

    assert get_settings().email_mode == "store"
    assert get_settings().email_interval_seconds == 10


def test_ses_mode_is_accepted_on_aws_with_an_address(monkeypatch, no_env_file):
    aws(monkeypatch)
    monkeypatch.setenv("SES_VERIFIED_TO", ADDRESS)
    monkeypatch.setenv("EMAIL_MODE", "ses")

    assert get_settings().email_mode == "ses"


def test_ses_mode_is_rejected_under_local(monkeypatch, no_env_file):
    monkeypatch.setenv("SES_VERIFIED_TO", ADDRESS)
    monkeypatch.setenv("EMAIL_MODE", "ses")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "EMAIL_MODE" in str(exc.value)
    assert ADDRESS not in str(exc.value)


@pytest.mark.parametrize("address", [None, "", "   "])
def test_ses_mode_is_rejected_without_a_verified_address(monkeypatch, no_env_file, address):
    aws(monkeypatch)
    if address is None:
        monkeypatch.delenv("SES_VERIFIED_TO", raising=False)
    else:
        monkeypatch.setenv("SES_VERIFIED_TO", address)
    monkeypatch.setenv("EMAIL_MODE", "ses")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "EMAIL_MODE" in str(exc.value)


def test_a_developer_env_file_cannot_turn_ses_on_in_tests(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(f"APP_ENV=aws\nEMAIL_MODE=ses\nSES_VERIFIED_TO={ADDRESS}\nEMAIL_INTERVAL_SECONDS=10\n")
    monkeypatch.setitem(Settings.model_config, "env_file", env_file)
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pw@127.0.0.1:5432/db")

    # Nothing is set here: the values come from the autouse fixture in conftest.py, which wins over the file.
    settings = get_settings()

    assert settings.app_env == "local"
    assert settings.email_mode == "store"
    assert settings.email_interval_seconds == 0


@pytest.fixture
def own_schema(database_url):
    # A schema of its own: these tests drop email_delivery, so they must not share the session's schema.
    name = f"test_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(database_url) as conn:
        init_schema(conn, name)
    yield name
    with psycopg.connect(database_url) as conn:
        conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))


def deliveries(conn):
    return conn.execute(
        "SELECT notification_id, status, attempts FROM email_delivery ORDER BY notification_id"
    ).fetchall()


def test_old_notifications_are_skipped_only_when_the_table_is_first_created(database_url, own_schema):
    with new_connection(database_url, own_schema) as conn:
        case_id = add_case(conn)
        conn.execute("DROP TABLE email_delivery")  # the database as it was before PR 14
        old = [conn.execute(INSERT_NOTIFICATION, (case_id, body)).fetchone()[0] for body in ("one", "two")]
        conn.commit()

        init_schema(conn, own_schema)  # the first start with the new table

        assert deliveries(conn) == [(old[0], "SKIPPED", 0), (old[1], "SKIPPED", 0)]

        conn.execute(INSERT_NOTIFICATION, (case_id, "new"))
        conn.commit()
        init_schema(conn, own_schema)  # a restart, or the seed

        assert [row[0] for row in deliveries(conn)] == old


def test_running_the_schema_again_keeps_what_the_table_holds(database_url, own_schema):
    with new_connection(database_url, own_schema) as conn:
        new = conn.execute(INSERT_NOTIFICATION, (add_case(conn), "x")).fetchone()[0]
        conn.execute("INSERT INTO email_delivery (notification_id, status, attempts) VALUES (%s, 'RETRY', 2)", (new,))
        conn.commit()

        init_schema(conn, own_schema)

        assert deliveries(conn) == [(new, "RETRY", 2)]


@pytest.mark.parametrize("status", ["SKIPPED", "SENDING", "SENT", "RETRY", "FAILED"])
def test_the_table_takes_each_status(db, status):
    new = db.execute(INSERT_NOTIFICATION, (add_case(db), "x")).fetchone()[0]

    db.execute("INSERT INTO email_delivery (notification_id, status) VALUES (%s, %s)", (new, status))


def test_the_table_refuses_an_unknown_status(db):
    new = db.execute(INSERT_NOTIFICATION, (add_case(db), "x")).fetchone()[0]

    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("INSERT INTO email_delivery (notification_id, status) VALUES (%s, 'LOST')", (new,))


def test_a_notification_has_at_most_one_delivery_row(db):
    new = db.execute(INSERT_NOTIFICATION, (add_case(db), "x")).fetchone()[0]
    db.execute("INSERT INTO email_delivery (notification_id, status) VALUES (%s, 'SENT')", (new,))

    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute("INSERT INTO email_delivery (notification_id, status) VALUES (%s, 'SENDING')", (new,))
