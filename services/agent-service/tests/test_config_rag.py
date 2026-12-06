"""The RAG and explanation settings (step 7.3): all optional, off by default, never printed."""

import os

import pytest

from app.config import Settings, get_settings, load_settings

KEY = "rf-decoy-api-key-0123456789"
NAMES = ("RAGFLOW_URL", "RAGFLOW_API_KEY", "RAGFLOW_DATASET_ID", "LAW_PASSAGES_FILE")


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path):
    get_settings.cache_clear()
    monkeypatch.setitem(Settings.model_config, "env_file", tmp_path / "no-such.env")
    yield
    get_settings.cache_clear()


def connection(monkeypatch, url="http://127.0.0.1:9380"):
    monkeypatch.setenv("RAGFLOW_URL", url)
    monkeypatch.setenv("RAGFLOW_API_KEY", KEY)
    monkeypatch.setenv("RAGFLOW_DATASET_ID", "dataset-abc")


def message_of() -> str:
    # The text the service prints when it cannot start.
    with pytest.raises(SystemExit) as exc:
        load_settings()
    return str(exc.value)


# ---------------------------------------------------------------- .env cannot change a test (the PR 6 lesson)
def test_conftest_sets_the_four_names_empty_and_the_numbers_to_their_defaults():
    assert all(os.environ.get(name) == "" for name in NAMES)
    assert os.environ.get("RAGFLOW_TIMEOUT_SECONDS") == "5"
    assert os.environ.get("EXPLAIN_BUDGET_SECONDS") == "15"


def test_a_dotenv_file_cannot_change_a_test(monkeypatch, tmp_path):
    # A .env that switches everything on, read exactly like the real one. The values set by conftest win.
    dotenv = tmp_path / "evil.env"
    dotenv.write_text(
        "RAGFLOW_URL=http://127.0.0.1:9380\nRAGFLOW_API_KEY=from-dotenv-0123456789\nRAGFLOW_DATASET_ID=ds\n"
        "RAGFLOW_TIMEOUT_SECONDS=30\nEXPLAIN_BUDGET_SECONDS=60\nLAW_PASSAGES_FILE=/etc/hosts\n"
    )
    monkeypatch.setitem(Settings.model_config, "env_file", dotenv)

    settings = get_settings()

    assert settings.ragflow_url is None and settings.ragflow_api_key is None
    assert settings.ragflow_dataset_id is None and settings.law_passages_file is None
    assert settings.ragflow_timeout_seconds == 5 and settings.explain_budget_seconds == 15


# ---------------------------------------------------------------- defaults
def test_defaults_are_off():
    settings = get_settings()
    assert settings.ragflow_url is None and settings.ragflow_api_key is None
    assert settings.ragflow_dataset_id is None and settings.law_passages_file is None
    assert settings.ragflow_timeout_seconds == 5
    assert settings.explain_budget_seconds == 15


def test_names_that_are_not_set_at_all_are_off(monkeypatch):
    for name in (*NAMES, "RAGFLOW_TIMEOUT_SECONDS", "EXPLAIN_BUDGET_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    settings = get_settings()
    assert settings.ragflow_url is None and settings.ragflow_timeout_seconds == 5
    assert settings.explain_budget_seconds == 15


def test_a_full_connection_is_accepted(monkeypatch):
    connection(monkeypatch)
    settings = get_settings()
    assert settings.ragflow_url == "http://127.0.0.1:9380"
    assert settings.ragflow_dataset_id == "dataset-abc"
    assert settings.ragflow_api_key.get_secret_value() == KEY


# ---------------------------------------------------------------- all or nothing
@pytest.mark.parametrize("missing", ["RAGFLOW_URL", "RAGFLOW_API_KEY", "RAGFLOW_DATASET_ID"])
def test_the_three_are_all_or_nothing(monkeypatch, missing):
    connection(monkeypatch)
    monkeypatch.setenv(missing, "")
    text = message_of()
    assert "RAGFLOW_URL, RAGFLOW_API_KEY and RAGFLOW_DATASET_ID" in text
    assert KEY not in text


# ---------------------------------------------------------------- the URL
@pytest.mark.parametrize("url", [
    "ftp://127.0.0.1:9380",
    "127.0.0.1:9380",
    "http://",
    "http://user:pass-secret@127.0.0.1:9380",
    "http://127.0.0.1:9380/?token=abc-secret",
    "http://127.0.0.1:9380/#frag-secret",
    "http://127.0.0.1:notaport",
])
def test_a_bad_url_is_refused_without_showing_it(monkeypatch, url):
    connection(monkeypatch, url)
    text = message_of()
    assert "RAGFLOW_URL" in text
    assert "secret" not in text and "notaport" not in text and KEY not in text


def test_under_local_the_host_must_be_127_0_0_1(monkeypatch):
    for host in ("http://10.0.1.5:9380", "http://localhost:9380", "https://rag.example.com"):
        connection(monkeypatch, host)
        assert "127.0.0.1" in message_of()


def test_under_aws_plain_http_is_allowed_for_a_private_ip(monkeypatch):
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")
    connection(monkeypatch, "http://10.0.1.5:9380")
    assert get_settings().ragflow_url == "http://10.0.1.5:9380"


@pytest.mark.parametrize("url", ["http://8.8.8.8:9380", "http://rag.example.com", "http://[2606:4700::1111]:9380"])
def test_under_aws_plain_http_to_a_public_or_named_host_is_refused(monkeypatch, url):
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")
    connection(monkeypatch, url)
    text = message_of()
    assert "https" in text and "example.com" not in text


def test_under_aws_https_is_allowed_for_any_host(monkeypatch):
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")
    connection(monkeypatch, "https://rag.example.com")
    assert get_settings().ragflow_url == "https://rag.example.com"


# ---------------------------------------------------------------- the file
def test_the_file_is_accepted_under_local_with_no_url(monkeypatch):
    monkeypatch.setenv("LAW_PASSAGES_FILE", "app/rules/law_passages.json")
    assert str(get_settings().law_passages_file) == "app/rules/law_passages.json"


def test_the_file_with_a_url_is_refused(monkeypatch):
    connection(monkeypatch)
    monkeypatch.setenv("LAW_PASSAGES_FILE", "app/rules/law_passages.json")
    text = message_of()
    assert "LAW_PASSAGES_FILE" in text and "law_passages.json" not in text


def test_the_file_under_aws_is_refused(monkeypatch):
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")
    monkeypatch.setenv("LAW_PASSAGES_FILE", "app/rules/law_passages.json")
    text = message_of()
    assert "LAW_PASSAGES_FILE" in text and "law_passages.json" not in text


# ---------------------------------------------------------------- the numbers
@pytest.mark.parametrize("name,value", [
    ("RAGFLOW_TIMEOUT_SECONDS", "0"), ("RAGFLOW_TIMEOUT_SECONDS", "31"),
    ("EXPLAIN_BUDGET_SECONDS", "4"), ("EXPLAIN_BUDGET_SECONDS", "61"),
])
def test_numbers_outside_their_range_are_refused(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    assert name in message_of()


@pytest.mark.parametrize("name,value", [
    ("RAGFLOW_TIMEOUT_SECONDS", "1"), ("RAGFLOW_TIMEOUT_SECONDS", "30"),
    ("EXPLAIN_BUDGET_SECONDS", "5"), ("EXPLAIN_BUDGET_SECONDS", "60"),
])
def test_numbers_at_the_edges_are_accepted(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    assert str(getattr(get_settings(), name.lower())) == value
