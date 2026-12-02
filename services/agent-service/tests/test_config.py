import pytest

from app.config import Settings, get_settings


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path):
    # Read settings from scratch, and never from a real .env on the laptop.
    get_settings.cache_clear()
    monkeypatch.setitem(Settings.model_config, "env_file", tmp_path / "no-such.env")
    yield
    get_settings.cache_clear()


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
