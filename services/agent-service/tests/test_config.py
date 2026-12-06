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


# The LLM settings (step 6.1). Defaults keep the running system on the fake model.
LLM_NAMES = ["LLM_MODE", "BEDROCK_MODEL_ID", "BEDROCK_REGION", "LLM_TIMEOUT_SECONDS", "BEDROCK_AWS_PROFILE"]


def test_llm_defaults_are_fake_and_safe(monkeypatch):
    for name in LLM_NAMES:
        monkeypatch.delenv(name, raising=False)

    s = get_settings()

    assert s.llm_mode == "fake"  # nothing reaches AWS by accident
    assert s.bedrock_model_id == "amazon.nova-pro-v1:0"
    assert s.bedrock_region == "us-east-1"
    assert s.llm_timeout_seconds == 15
    assert s.bedrock_aws_profile is None


def test_llm_settings_load_from_the_environment(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "bedrock")
    monkeypatch.setenv("BEDROCK_AWS_PROFILE", "issta-dev")
    monkeypatch.setenv("BEDROCK_REGION", "us-west-2")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "amazon.nova-lite-v1:0")
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "20")

    s = get_settings()

    assert (s.llm_mode, s.bedrock_aws_profile, s.bedrock_region) == ("bedrock", "issta-dev", "us-west-2")
    assert (s.bedrock_model_id, s.llm_timeout_seconds) == ("amazon.nova-lite-v1:0", 20)


@pytest.mark.parametrize("value", ["openai", "Fake", "", "bedrock "])
def test_unknown_llm_mode_is_refused_with_its_name(monkeypatch, value):
    monkeypatch.setenv("LLM_MODE", value)

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "LLM_MODE" in str(exc.value)


@pytest.mark.parametrize("value", ["0", "-1", "121", "abc", "1.5"])
def test_llm_timeout_must_be_a_whole_number_from_1_to_120(monkeypatch, value):
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", value)

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "LLM_TIMEOUT_SECONDS" in str(exc.value)


@pytest.mark.parametrize("name", ["BEDROCK_MODEL_ID", "BEDROCK_REGION"])
def test_bedrock_model_and_region_must_not_be_empty(monkeypatch, name):
    monkeypatch.setenv(name, "")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert name in str(exc.value)


def test_local_bedrock_needs_a_profile(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "bedrock")
    monkeypatch.delenv("BEDROCK_AWS_PROFILE", raising=False)

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "BEDROCK_AWS_PROFILE" in str(exc.value)


def test_aws_must_not_name_a_profile(monkeypatch):
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")
    monkeypatch.setenv("LLM_MODE", "bedrock")
    monkeypatch.setenv("BEDROCK_AWS_PROFILE", "issta-dev")

    with pytest.raises(SystemExit) as exc:
        get_settings()

    assert "BEDROCK_AWS_PROFILE" in str(exc.value)


def test_fake_mode_ignores_the_profile_rule(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "fake")
    monkeypatch.setenv("BEDROCK_AWS_PROFILE", "issta-dev")

    assert get_settings().bedrock_aws_profile == "issta-dev"


def test_llm_settings_are_not_printed_in_the_settings_text(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "bedrock")
    monkeypatch.setenv("BEDROCK_AWS_PROFILE", "issta-dev")

    assert "AKIA" not in repr(get_settings())
