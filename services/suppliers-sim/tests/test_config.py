import pytest

from app.config import Settings, get_settings


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path):
    # Read settings from scratch, and never from a real .env on the laptop.
    get_settings.cache_clear()
    monkeypatch.setitem(Settings.model_config, "env_file", tmp_path / "no-such.env")
    yield
    get_settings.cache_clear()


LOCAL_URL = "postgresql://user:pw@127.0.0.1:5432/db"
WEBHOOK_URL = "http://127.0.0.1:8000/webhooks/airline"
GOOD_KEY = "a-key-of-sixteen-chars-or-more"


@pytest.fixture(autouse=True)
def valid_database_url(monkeypatch):
    # Every test starts with a valid DATABASE_URL; the tests that need another one override it.
    monkeypatch.setenv("DATABASE_URL", LOCAL_URL)


@pytest.fixture(autouse=True)
def valid_webhook_settings(monkeypatch):
    # Same idea for the webhook settings.
    monkeypatch.setenv("TRIPS_WEBHOOK_URL", WEBHOOK_URL)
    monkeypatch.setenv("WEBHOOK_KEY", GOOD_KEY)


def test_app_env_set_loads(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")

    assert get_settings().app_env == "local"


def test_app_env_missing_exits_with_variable_name(monkeypatch):
    monkeypatch.delenv("APP_ENV", raising=False)

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "APP_ENV" in str(exc.value)


def test_app_env_invalid_value_exits_with_variable_name(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "APP_ENV" in str(exc.value)


def test_database_url_missing_exits_with_variable_name(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.delenv("DATABASE_URL")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "DATABASE_URL" in str(exc.value)


@pytest.mark.parametrize("host", ["localhost", "db.example.com"])
def test_local_env_rejects_other_hosts(monkeypatch, host):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("DATABASE_URL", f"postgresql://user:pw@{host}:5432/db")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "DATABASE_URL" in str(exc.value)


def test_aws_env_accepts_other_hosts(monkeypatch):
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pw@db.internal:5432/db")

    assert get_settings().database_url.endswith("@db.internal:5432/db")


@pytest.mark.parametrize("name", ["TRIPS_WEBHOOK_URL", "WEBHOOK_KEY"])
def test_webhook_settings_missing_exit_with_variable_name(monkeypatch, name):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.delenv(name)

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert name in str(exc.value)


@pytest.mark.parametrize("host", ["localhost", "trips.example.com"])
def test_local_env_rejects_other_webhook_hosts(monkeypatch, host):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("TRIPS_WEBHOOK_URL", f"http://{host}:8000/webhooks/airline")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "TRIPS_WEBHOOK_URL" in str(exc.value)


def test_aws_env_accepts_another_webhook_host(monkeypatch):
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("TRIPS_WEBHOOK_URL", "http://trips.internal:8000/webhooks/airline")

    assert get_settings().trips_webhook_url.startswith("http://trips.internal")


def test_short_key_is_refused_and_not_printed(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("WEBHOOK_KEY", "too-short-key")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "WEBHOOK_KEY" in str(exc.value)
    assert "too-short-key" not in str(exc.value)


def test_key_is_hidden_in_the_text_of_the_settings(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")

    settings = get_settings()

    assert GOOD_KEY not in repr(settings)
    assert GOOD_KEY not in str(settings)
    assert settings.webhook_key.get_secret_value() == GOOD_KEY
