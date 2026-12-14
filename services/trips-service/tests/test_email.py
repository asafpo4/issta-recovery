"""PR 14: the email settings, the email_delivery table, the one-time skip (14.2), the sender (14.3) and
its thread in main.py (14.4)."""

import logging
import uuid

import psycopg
import pytest
from botocore.awsrequest import AWSResponse
from fastapi.testclient import TestClient
from botocore.exceptions import (
    ClientError,
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    NoCredentialsError,
    ReadTimeoutError,
    SSLError,
)
from psycopg import sql
from psycopg.pq import TransactionStatus

from app import email
from app import main as main_module
from app.config import Settings, get_settings
from app.db import connect, init_schema
from app.email_html import build_html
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


# ---------------------------------------------------------------- the sender (14.3)

SECRET_BODY = "Your flight is cancelled. http://example.invalid/offers/secret-token-123"
URL = "https://email.us-east-1.amazonaws.com/"


class FakeSes:
    """Stands for the SES client. Each call takes the next outcome: None = accepted, an exception = raised.
    `watch` runs during the call and its result is kept, so a test can look at the database at that moment."""

    def __init__(self, *outcomes, watch=None):
        self.outcomes, self.watch = list(outcomes), watch
        self.calls, self.seen = [], []

    def send_email(self, **request):
        self.calls.append(request)
        if self.watch:
            self.seen.append(self.watch())
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if outcome is not None:
            raise outcome
        return {"MessageId": "m-1"}


def ses_settings(mode="ses"):
    # model_copy skips the validators: ses is refused under local, and these tests only use a fake client.
    return get_settings().model_copy(update={"email_mode": mode, "ses_verified_to": ADDRESS})


def add_notification(db, *, booking_email=ADDRESS, body=SECRET_BODY, flight="6H100"):
    case_id = add_case(db, flight_number=flight)
    db.execute(
        "UPDATE booking SET traveler_email = %s WHERE id = (SELECT booking_id FROM case_ WHERE id = %s)",
        (booking_email, case_id),
    )
    notification_id = db.execute(INSERT_NOTIFICATION, (case_id, body)).fetchone()[0]
    db.commit()
    return notification_id


def run(db, client, settings=None):
    email.deliver_pending(db, client, settings or ses_settings())


def state(db, notification_id):
    row = db.execute(
        "SELECT status, attempts FROM email_delivery WHERE notification_id = %s", (notification_id,)
    ).fetchone()
    db.commit()
    return row


def error_answer():
    return ClientError({"Error": {"Code": "Throttling", "Message": f"slow down {ADDRESS}"}}, "SendEmail")


def test_the_verified_traveler_gets_the_stored_text(db):
    new = add_notification(db)
    ses = FakeSes()

    run(db, ses)

    assert ses.calls == [
        {
            "FromEmailAddress": ADDRESS,
            "Destination": {"ToAddresses": [ADDRESS]},
            "Content": {
                "Simple": {
                    "Subject": {"Data": "Issta: update about your trip", "Charset": "UTF-8"},
                    "Body": {
                        "Text": {"Data": SECRET_BODY, "Charset": "UTF-8"},
                        "Html": {"Data": build_html(SECRET_BODY), "Charset": "UTF-8"},
                    },
                    "Attachments": [email.LOGO_ATTACHMENT],
                }
            },
        }
    ]
    assert state(db, new) == ("SENT", 1)


def test_the_address_match_ignores_case(db):
    new = add_notification(db, booking_email="Traveler@Example.COM")
    ses = FakeSes()

    run(db, ses)

    assert len(ses.calls) == 1
    assert state(db, new) == ("SENT", 1)


def test_another_travelers_notification_is_skipped(db):
    new = add_notification(db, booking_email="someone.else@example.com")
    ses = FakeSes()

    run(db, ses)

    assert ses.calls == []
    assert state(db, new) == ("SKIPPED", 0)


@pytest.mark.parametrize("client", [None, FakeSes()], ids=["no client", "client given by mistake"])
def test_store_mode_skips_everything(db, client):
    new = add_notification(db)

    run(db, client, ses_settings("store"))

    assert client is None or client.calls == []
    assert state(db, new) == ("SKIPPED", 0)


def test_a_second_pass_sends_nothing(db):
    add_notification(db)
    ses = FakeSes()

    run(db, ses)
    run(db, ses)

    assert len(ses.calls) == 1


def test_sending_is_committed_and_no_transaction_is_open_during_the_call(db, database_url, test_schema):
    new = add_notification(db)

    def watch():
        with new_connection(database_url, test_schema) as other:  # sees only committed rows
            committed = other.execute(
                "SELECT status FROM email_delivery WHERE notification_id = %s", (new,)
            ).fetchone()
        return committed, db.info.transaction_status

    ses = FakeSes(watch=watch)

    run(db, ses)

    assert ses.seen == [(("SENDING",), TransactionStatus.IDLE)]


def test_a_row_left_in_sending_is_never_sent_again(db):
    new = add_notification(db)
    db.execute(
        "INSERT INTO email_delivery (notification_id, status, attempts) VALUES (%s, 'SENDING', 1)", (new,)
    )
    db.commit()
    ses = FakeSes()

    run(db, ses)

    assert ses.calls == []
    assert state(db, new) == ("SENDING", 1)


def test_a_crash_during_the_call_leaves_sending(db):
    new = add_notification(db)

    with pytest.raises(KeyboardInterrupt):  # stands for the process being stopped in the middle
        run(db, FakeSes(KeyboardInterrupt()))
    ses = FakeSes()
    run(db, ses)

    assert ses.calls == []
    assert state(db, new) == ("SENDING", 1)


NOT_SENT = [
    error_answer(),
    EndpointConnectionError(endpoint_url=URL),
    ConnectTimeoutError(endpoint_url=URL),
    NoCredentialsError(),
]
MAYBE_SENT = [
    ReadTimeoutError(endpoint_url=URL),
    ConnectionClosedError(endpoint_url=URL),
    SSLError(endpoint_url=URL, error="x"),
    RuntimeError("anything unknown"),
]


@pytest.mark.parametrize("error", NOT_SENT, ids=lambda e: type(e).__name__)
def test_surely_not_sent_is_tried_three_times_then_failed(db, error):
    new = add_notification(db)
    ses = FakeSes(error, error, error)
    states = []

    for _ in range(4):
        run(db, ses)
        states.append(state(db, new))

    assert states == [("RETRY", 1), ("RETRY", 2), ("FAILED", 3), ("FAILED", 3)]
    assert len(ses.calls) == 3


def test_a_retry_can_succeed(db):
    new = add_notification(db)
    ses = FakeSes(error_answer())

    run(db, ses)
    run(db, ses)

    assert state(db, new) == ("SENT", 2)


@pytest.mark.parametrize("error", MAYBE_SENT, ids=lambda e: type(e).__name__)
def test_maybe_sent_is_failed_at_once(db, error):
    new = add_notification(db)
    ses = FakeSes(error)

    run(db, ses)
    run(db, ses)

    assert state(db, new) == ("FAILED", 1)
    assert len(ses.calls) == 1


def test_one_failing_send_does_not_stop_the_others(db):
    first = add_notification(db, flight="6H100")
    second = add_notification(db, flight="6H200")

    run(db, FakeSes(RuntimeError("boom")))

    assert state(db, first) == ("FAILED", 1)
    assert state(db, second) == ("SENT", 1)


def test_a_database_error_on_one_notification_does_not_stop_the_others(db, monkeypatch):
    first = add_notification(db, flight="6H100")
    second = add_notification(db, flight="6H200")
    real_claim = email._claim

    def claim(conn, notification_id, settings, client):
        if notification_id == first:
            with conn.transaction():
                conn.execute("SELECT 1 / 0")
        return real_claim(conn, notification_id, settings, client)

    monkeypatch.setattr(email, "_claim", claim)

    run(db, FakeSes())

    assert state(db, first) is None  # nothing was claimed: the next pass tries it again
    assert state(db, second) == ("SENT", 1)


def test_logs_have_the_id_status_and_error_class_only(db, caplog):
    sent = add_notification(db, flight="6H100")
    retried = add_notification(db, flight="6H200")
    failed = add_notification(db, flight="6H300")

    with caplog.at_level(logging.DEBUG, logger="app.email"):
        run(db, FakeSes(None, error_answer(), RuntimeError(f"{ADDRESS} {SECRET_BODY}")))

    assert [r.getMessage() for r in caplog.records if r.name == "app.email"] == [
        f"email of notification {sent}: SENT",
        f"email of notification {retried}: RETRY (ClientError)",
        f"email of notification {failed}: FAILED (RuntimeError)",
    ]
    assert all(r.exc_info is None for r in caplog.records)
    for secret in (ADDRESS, "secret-token-123", "slow down", "cancelled"):
        assert secret not in caplog.text


def test_unfinished_rows_are_reported_by_count(db, caplog):
    new = add_notification(db)
    with caplog.at_level(logging.WARNING, logger="app.email"):
        email.warn_about_unfinished(db)
        assert caplog.records == []

        db.execute("INSERT INTO email_delivery (notification_id, status) VALUES (%s, 'SENDING')", (new,))
        db.commit()
        email.warn_about_unfinished(db)

    assert [r.getMessage() for r in caplog.records] == [
        "1 email(s) were left in SENDING and are not sent again"
    ]


@pytest.fixture
def fake_aws_keys(monkeypatch, tmp_path):
    # Invented keys, and no real profile or instance role. The requests below never leave the process.
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "none"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "none"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setattr("boto3.DEFAULT_SESSION", None)


class Raw:
    def __init__(self, content):
        self.content = content

    def stream(self, **kwargs):
        yield self.content


@pytest.mark.parametrize("outcome", ["http 500", "read timeout"])
def test_the_real_client_makes_one_attempt_only(db, fake_aws_keys, outcome):
    new = add_notification(db)
    client = email.make_ses_client(ses_settings())
    attempts = []

    def answer(request, **kwargs):  # replaces the network: botocore uses this instead of sending
        attempts.append(request.url)
        if outcome == "read timeout":
            raise ReadTimeoutError(endpoint_url=URL)
        return AWSResponse(request.url, 500, {}, Raw(b'{"message": "internal"}'))

    client.meta.events.register("before-send", answer)

    run(db, client)

    assert len(attempts) == 1
    assert client.meta.config.retries["total_max_attempts"] == 1
    assert state(db, new) == (("RETRY", 1) if outcome == "http 500" else ("FAILED", 1))


# ---------------------------------------------------------------- the thread in main.py (14.4)


class FakeThread:
    """Stands for TimerThread: records what main.py builds and runs nothing."""

    def __init__(self, run, interval):
        self.job, self.interval, self.name = run, interval, "timers"
        self.events = []

    def start(self):
        self.events.append("start")

    def stop(self):
        self.events.append("stop")


@pytest.fixture
def startup(monkeypatch, db, test_schema):
    """The app's real startup on the test schema. Returns the threads it made and the SES clients it built."""
    threads, clients = [], []

    def thread(run, interval):
        threads.append(FakeThread(run, interval))
        return threads[-1]

    def client(settings):
        clients.append(object())
        return clients[-1]

    monkeypatch.setattr(main_module, "connect", lambda: connect(test_schema))
    # The real one creates the "trips" schema; the test schema already has its tables.
    monkeypatch.setattr(main_module, "init_schema", lambda conn: None)
    monkeypatch.setattr(main_module, "TimerThread", thread)
    monkeypatch.setattr(email, "make_ses_client", client)
    return threads, clients


def run_startup():
    with TestClient(main_module.app):
        pass


def use_settings(monkeypatch, **changes):
    settings = get_settings().model_copy(update=changes)
    monkeypatch.setattr(main_module, "get_settings", lambda: settings)
    return settings


def test_interval_0_starts_no_email_thread(monkeypatch, startup):
    threads, clients = startup
    use_settings(monkeypatch, email_mode="ses", ses_verified_to=ADDRESS, email_interval_seconds=0)

    run_startup()

    assert threads == []
    assert clients == []


def test_store_mode_builds_no_ses_client(monkeypatch, startup):
    threads, clients = startup
    use_settings(monkeypatch, email_interval_seconds=10)

    run_startup()

    assert clients == []
    assert [(t.name, t.interval, t.events) for t in threads] == [("email", 10, ["start", "stop"])]


def test_ses_mode_builds_one_client_for_all_passes(monkeypatch, startup):
    threads, clients = startup
    use_settings(monkeypatch, email_mode="ses", ses_verified_to=ADDRESS, email_interval_seconds=10)
    passed = []
    monkeypatch.setattr(email, "deliver_pending", lambda conn, client, settings: passed.append((conn, client)))

    with TestClient(main_module.app):
        threads[0].job()
        threads[0].job()

    assert len(clients) == 1
    assert [client for _, client in passed] == [clients[0], clients[0]]
    first, second = (conn for conn, _ in passed)
    assert first is not second  # each pass opens its own connection
    assert first.closed and second.closed


def test_the_timers_thread_is_built_as_before(monkeypatch, startup):
    threads, _ = startup
    use_settings(monkeypatch, timer_interval_seconds=300, email_interval_seconds=0)

    run_startup()

    assert [(t.job, t.interval, t.name, t.events) for t in threads] == [
        (main_module.run_timers_once, 300, "timers", ["start", "stop"])
    ]


def test_startup_reports_unfinished_rows_also_with_interval_0(monkeypatch, startup, db, caplog):
    new = add_notification(db)
    db.execute("INSERT INTO email_delivery (notification_id, status) VALUES (%s, 'SENDING')", (new,))
    db.commit()

    with caplog.at_level(logging.WARNING, logger="app.email"):
        run_startup()

    assert [r.getMessage() for r in caplog.records if r.name == "app.email"] == [
        "1 email(s) were left in SENDING and are not sent again"
    ]


@pytest.mark.parametrize("client, expected", [(None, ("SKIPPED", 0)), (FakeSes(), ("SENT", 1))])
def test_one_real_pass_handles_a_waiting_notification_and_commits(
    monkeypatch, db, database_url, test_schema, client, expected
):
    new = add_notification(db)
    monkeypatch.setattr(main_module, "connect", lambda: connect(test_schema))
    if client:
        use_settings(monkeypatch, email_mode="ses", ses_verified_to=ADDRESS)

    main_module.run_email_once(client)

    with new_connection(database_url, test_schema) as other:
        row = other.execute(
            "SELECT status, attempts FROM email_delivery WHERE notification_id = %s", (new,)
        ).fetchone()
    assert row == expected


def test_a_failed_pass_is_logged_as_email_and_does_not_raise(monkeypatch, caplog):
    def broken():
        raise psycopg.OperationalError(f"no database for {ADDRESS}")

    monkeypatch.setattr(main_module, "connect", broken)

    with caplog.at_level(logging.ERROR):
        main_module.run_email_once(None)

    assert [r.getMessage() for r in caplog.records] == ["email pass failed: OperationalError"]


# ---------------------------------------------------------------- our INFO lines in the journal (14.5)


@pytest.fixture(autouse=True)
def app_logger_as_before():
    # The startup adds a handler to the "app" logger: put it back, so no test leaves it to the next one.
    logger = logging.getLogger("app")
    before = logger.level, list(logger.handlers)
    logger.handlers = []
    yield logger
    logger.setLevel(before[0])
    logger.handlers = before[1]


def test_a_sent_email_is_visible_after_the_startup(startup, db, monkeypatch, capsys):
    new = add_notification(db)

    run_startup()
    email.deliver_pending(db, FakeSes(), ses_settings())

    assert f"INFO app.email: email of notification {new}: SENT" in capsys.readouterr().err.splitlines()


def test_only_the_app_logger_goes_to_info(startup, app_logger_as_before):
    others = ["", "httpx2", "botocore", "boto3", "urllib3"]
    before = [logging.getLogger(name).getEffectiveLevel() for name in others]

    run_startup()
    run_startup()  # a second start must not print every line twice

    assert app_logger_as_before.level == logging.INFO
    assert len(app_logger_as_before.handlers) == 1
    assert [logging.getLogger(name).getEffectiveLevel() for name in others] == before
