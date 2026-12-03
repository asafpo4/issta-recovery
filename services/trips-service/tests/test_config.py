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
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")  # AWS: the endpoint must be empty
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
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")  # AWS: the endpoint must be empty
    monkeypatch.setenv("SUPPLIERS_URL", "http://suppliers.internal:8001")

    assert get_settings().suppliers_url == "http://suppliers.internal:8001"


def test_local_env_without_sqs_endpoint_is_refused(monkeypatch):
    # Under local, boto3 must talk only to moto. No endpoint means the real AWS would be used.
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.delenv("SQS_ENDPOINT_URL")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "SQS_ENDPOINT_URL" in str(exc.value)


@pytest.mark.parametrize("endpoint", ["", "http://localhost:5000", "https://sqs.us-east-1.amazonaws.com"])
def test_local_env_rejects_empty_or_other_sqs_endpoints(monkeypatch, endpoint):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("SQS_ENDPOINT_URL", endpoint)

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "SQS_ENDPOINT_URL" in str(exc.value)


def test_local_env_accepts_moto_endpoint(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "http://127.0.0.1:5000")

    assert get_settings().sqs_endpoint_url == "http://127.0.0.1:5000"


def test_aws_env_with_sqs_endpoint_is_refused(monkeypatch):
    # On AWS the endpoint must be empty, so the code never points at a fake queue.
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "http://127.0.0.1:5000")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "SQS_ENDPOINT_URL" in str(exc.value)


def test_aws_env_with_empty_sqs_endpoint_is_none(monkeypatch):
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")

    assert get_settings().sqs_endpoint_url is None


@pytest.mark.parametrize("name", ["JOBS_QUEUE_NAME", "AWS_REGION"])
def test_queue_name_and_region_are_required(monkeypatch, name):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.delenv(name)

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert name in str(exc.value)


def test_webhook_key_missing_exits_with_variable_name(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.delenv("WEBHOOK_KEY")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "WEBHOOK_KEY" in str(exc.value)


def test_webhook_key_shorter_than_16_is_refused(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("WEBHOOK_KEY", "x" * 15)

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "WEBHOOK_KEY" in str(exc.value)


def test_webhook_key_of_16_is_accepted(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("WEBHOOK_KEY", "x" * 16)

    assert get_settings().webhook_key.get_secret_value() == "x" * 16


def test_webhook_key_is_hidden_in_the_settings_text(monkeypatch):
    # A printed Settings object must never show the key.
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("WEBHOOK_KEY", "keep-this-secret-0123456789")

    assert "keep-this-secret-0123456789" not in repr(get_settings())
    assert "keep-this-secret-0123456789" not in str(get_settings())


def test_internal_key_missing_exits_with_variable_name(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.delenv("INTERNAL_KEY")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "INTERNAL_KEY" in str(exc.value)


def test_internal_key_shorter_than_16_is_refused(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("INTERNAL_KEY", "x" * 15)

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "INTERNAL_KEY" in str(exc.value)


def test_internal_key_of_16_is_accepted(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("INTERNAL_KEY", "x" * 16)

    assert get_settings().internal_key.get_secret_value() == "x" * 16


def test_internal_key_is_hidden_in_the_settings_text(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("INTERNAL_KEY", "keep-this-secret-0123456789")

    assert "keep-this-secret-0123456789" not in repr(get_settings())
    assert "keep-this-secret-0123456789" not in str(get_settings())


def test_public_base_url_missing_exits_with_variable_name(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.delenv("PUBLIC_BASE_URL")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "PUBLIC_BASE_URL" in str(exc.value)


def test_public_base_url_must_be_127_0_0_1_under_local(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://localhost:8000")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "PUBLIC_BASE_URL" in str(exc.value)


def test_public_base_url_can_be_a_public_address_on_aws(monkeypatch):
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://203.0.113.10:8000")

    assert get_settings().public_base_url == "http://203.0.113.10:8000"


def test_agent_url_missing_exits_with_variable_name(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.delenv("AGENT_URL")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "AGENT_URL" in str(exc.value)


@pytest.mark.parametrize("url", ["http://localhost:8002", "http://203.0.113.10:8002"])
def test_agent_url_must_be_127_0_0_1_under_local(monkeypatch, url):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("AGENT_URL", url)

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "AGENT_URL" in str(exc.value)


def test_agent_url_can_be_another_address_on_aws(monkeypatch):
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")
    monkeypatch.setenv("AGENT_URL", "http://203.0.113.10:8002")

    assert get_settings().agent_url == "http://203.0.113.10:8002"
