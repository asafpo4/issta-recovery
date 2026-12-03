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


# The queue settings (same names and rules as trips-service)
def test_queue_settings_load():
    settings = get_settings()

    assert settings.sqs_endpoint_url == "http://127.0.0.1:5000"
    assert settings.jobs_queue_name == "asaf-issta-jobs"
    assert settings.aws_region == "us-east-1"


@pytest.mark.parametrize("name", ["SQS_ENDPOINT_URL", "JOBS_QUEUE_NAME", "AWS_REGION"])
def test_each_queue_setting_is_required(monkeypatch, name):
    monkeypatch.delenv(name, raising=False)

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert name in str(exc.value)


def test_local_without_endpoint_is_refused(monkeypatch):
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "SQS_ENDPOINT_URL" in str(exc.value)


def test_local_with_localhost_is_refused(monkeypatch):
    monkeypatch.setenv("SQS_ENDPOINT_URL", "http://localhost:5000")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "SQS_ENDPOINT_URL" in str(exc.value)


def test_aws_with_an_endpoint_is_refused(monkeypatch):
    monkeypatch.setenv("APP_ENV", "aws")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "SQS_ENDPOINT_URL" in str(exc.value)


def test_aws_with_empty_endpoint_loads(monkeypatch):
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")

    assert get_settings().sqs_endpoint_url is None


# SUPPLIERS_URL (same rules as in trips-service)
def test_suppliers_url_loads():
    assert get_settings().suppliers_url == "http://127.0.0.1:8001"


def test_suppliers_url_is_required(monkeypatch):
    monkeypatch.delenv("SUPPLIERS_URL", raising=False)

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "SUPPLIERS_URL" in str(exc.value)


@pytest.mark.parametrize("url", ["http://localhost:8001", "http://10.0.0.5:8001", "http://example.com"])
def test_local_suppliers_url_must_be_127_0_0_1(monkeypatch, url):
    monkeypatch.setenv("SUPPLIERS_URL", url)

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "SUPPLIERS_URL" in str(exc.value)


def test_aws_accepts_another_host(monkeypatch):
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")
    monkeypatch.setenv("SUPPLIERS_URL", "http://127.0.0.1:8001")  # the three services share one machine on AWS

    assert get_settings().suppliers_url == "http://127.0.0.1:8001"


# TRIPS_URL and INTERNAL_KEY (4.8b)
def test_trips_url_and_internal_key_load():
    settings = get_settings()

    assert settings.trips_url == "http://127.0.0.1:8000"
    assert settings.internal_key.get_secret_value() == "test-internal-key-0123456789"


@pytest.mark.parametrize("name", ["TRIPS_URL", "INTERNAL_KEY"])
def test_trips_settings_are_required(monkeypatch, name):
    monkeypatch.delenv(name, raising=False)

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert name in str(exc.value)


@pytest.mark.parametrize("url", ["http://localhost:8000", "http://10.0.0.5:8000", "http://example.com"])
def test_local_trips_url_must_be_127_0_0_1(monkeypatch, url):
    monkeypatch.setenv("TRIPS_URL", url)

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "TRIPS_URL" in str(exc.value)


def test_internal_key_must_have_16_characters(monkeypatch):
    monkeypatch.setenv("INTERNAL_KEY", "short")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "INTERNAL_KEY" in str(exc.value)


def test_internal_key_is_not_in_the_settings_text():
    assert "test-internal-key" not in repr(get_settings())
