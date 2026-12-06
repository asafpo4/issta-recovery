"""The Langfuse settings (step 6.5): all optional, off by default, never printed."""

import pytest

from app.config import Settings, get_settings

SECRET = "sk-lf-test-secret-value-0123456789"
NAMES = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST", "LANGFUSE_TRACING_ENVIRONMENT")


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path):
    # Read settings from scratch, and never from a real .env on the laptop.
    get_settings.cache_clear()
    monkeypatch.setitem(Settings.model_config, "env_file", tmp_path / "no-such.env")
    yield
    get_settings.cache_clear()


def set_connection(monkeypatch, host="https://us.cloud.langfuse.com"):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test-public")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", SECRET)
    monkeypatch.setenv("LANGFUSE_HOST", host)


def test_conftest_sets_all_four_names_empty():
    # conftest sets them to "" (not just removes them), so a real .env cannot switch tracing on in a test.
    import os

    assert all(os.environ.get(name) == "" for name in NAMES)


def test_defaults_are_off():
    settings = get_settings()

    assert settings.langfuse_public_key is None
    assert settings.langfuse_secret_key is None
    assert settings.langfuse_host is None
    assert settings.langfuse_tracing_environment is None
    assert settings.langfuse_enabled is False


def test_names_that_are_not_set_at_all_are_off(monkeypatch):
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)

    assert get_settings().langfuse_enabled is False


def test_all_three_set_turns_tracing_on(monkeypatch):
    set_connection(monkeypatch)

    settings = get_settings()

    assert settings.langfuse_enabled is True
    assert settings.langfuse_public_key == "pk-lf-test-public"
    assert settings.langfuse_secret_key.get_secret_value() == SECRET
    assert settings.langfuse_host == "https://us.cloud.langfuse.com"


@pytest.mark.parametrize("missing", ["LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"])
def test_a_partial_connection_stops_startup_and_names_the_variables(monkeypatch, missing):
    set_connection(monkeypatch)
    monkeypatch.setenv(missing, "")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    text = str(exc.value)
    assert "LANGFUSE_PUBLIC_KEY" in text and "LANGFUSE_SECRET_KEY" in text and "LANGFUSE_HOST" in text
    assert SECRET not in text and "pk-lf-test-public" not in text


def test_a_partial_connection_when_a_name_is_not_set_at_all(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test-public")
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)

    with pytest.raises(SystemExit):
        get_settings()


def test_the_secret_key_is_not_in_repr_or_str(monkeypatch):
    set_connection(monkeypatch)
    settings = get_settings()

    assert SECRET not in repr(settings)
    assert SECRET not in str(settings)
    assert SECRET not in repr(settings.langfuse_secret_key)


@pytest.mark.parametrize("host", ["http://langfuse.example.com", "http://localhost:3000", "http://10.0.0.5:3000"])
def test_plain_http_is_refused_unless_the_host_is_127_0_0_1(monkeypatch, host):
    set_connection(monkeypatch, host=host)

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "LANGFUSE_HOST" in str(exc.value)


def test_plain_http_on_127_0_0_1_is_allowed(monkeypatch):
    set_connection(monkeypatch, host="http://127.0.0.1:3000")

    assert get_settings().langfuse_enabled is True


@pytest.mark.parametrize("host", ["us.cloud.langfuse.com", "ftp://example.com", "https://", "not a url"])
def test_a_host_that_is_not_an_http_url_is_refused(monkeypatch, host):
    set_connection(monkeypatch, host=host)

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "LANGFUSE_HOST" in str(exc.value)


def test_environment_defaults_to_app_env():
    assert get_settings().langfuse_environment == "local"


def test_environment_can_be_set(monkeypatch):
    monkeypatch.setenv("LANGFUSE_TRACING_ENVIRONMENT", "dev")

    settings = get_settings()

    assert settings.langfuse_tracing_environment == "dev"
    assert settings.langfuse_environment == "dev"


@pytest.mark.parametrize("value", ["Dev", "has space", "a" * 41, "langfuse-x", "dev!", "ünï"])
def test_a_bad_environment_name_stops_startup(monkeypatch, value):
    monkeypatch.setenv("LANGFUSE_TRACING_ENVIRONMENT", value)

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "LANGFUSE_TRACING_ENVIRONMENT" in str(exc.value)


def test_environment_may_be_40_characters_with_dash_and_underscore(monkeypatch):
    monkeypatch.setenv("LANGFUSE_TRACING_ENVIRONMENT", "a-b_" + "c" * 36)

    assert get_settings().langfuse_environment == "a-b_" + "c" * 36
