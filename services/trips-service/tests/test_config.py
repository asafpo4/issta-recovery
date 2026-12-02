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
LOCAL_SUPPLIERS = "http://127.0.0.1:8001"


@pytest.fixture(autouse=True)
def valid_database_url(monkeypatch):
    # Every test starts with a valid DATABASE_URL; the tests that need another one override it.
    monkeypatch.setenv("DATABASE_URL", LOCAL_URL)
    monkeypatch.setenv("SUPPLIERS_URL", LOCAL_SUPPLIERS)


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


def test_suppliers_url_missing_exits_with_variable_name(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.delenv("SUPPLIERS_URL")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "SUPPLIERS_URL" in str(exc.value)


@pytest.mark.parametrize("host", ["localhost", "suppliers.example.com"])
def test_local_env_rejects_other_suppliers_hosts(monkeypatch, host):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("SUPPLIERS_URL", f"http://{host}:8001")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "SUPPLIERS_URL" in str(exc.value)


def test_aws_env_accepts_another_suppliers_host(monkeypatch):
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SUPPLIERS_URL", "http://suppliers.internal:8001")

    assert get_settings().suppliers_url == "http://suppliers.internal:8001"
