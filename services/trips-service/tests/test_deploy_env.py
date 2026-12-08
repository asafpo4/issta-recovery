"""The .env file that deploy/write_env.sh writes for this service (step 13.3): its settings must load from it."""

import subprocess
from pathlib import Path

import pytest

from app.config import Settings

SCRIPT = Path(__file__).resolve().parents[3] / "deploy" / "write_env.sh"
VALUES = {
    "EC2_HOST": "203.0.113.7",
    "POSTGRES_PASSWORD": "pg-password-0123456789",
    "WEBHOOK_KEY": "webhook-key-0123456789",
    "INTERNAL_KEY": "internal-key-0123456789",
    "DEMO_KEY": "demo-key-0123456789abcd",
    "SES_VERIFIED_TO": "someone@example.com",
    "LANGFUSE_PUBLIC_KEY": "pk-lf-0000",
    "LANGFUSE_SECRET_KEY": "sk-lf-0000",
    "LANGFUSE_HOST": "https://us.cloud.langfuse.com",
}
OPTIONAL = ["SES_VERIFIED_TO", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"]


def load(tmp_path, monkeypatch, values):
    result = subprocess.run(
        ["bash", str(SCRIPT), str(tmp_path)],
        env={"PATH": "/usr/bin:/bin", **values},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    # Only the file may decide: the variables of the test run are removed.
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    return Settings(_env_file=tmp_path / "services" / "trips-service" / ".env")


def test_the_written_file_loads(tmp_path, monkeypatch):
    s = load(tmp_path, monkeypatch, VALUES)
    assert s.app_env == "aws" and s.sqs_endpoint_url is None
    assert s.database_url == "postgresql://issta:pg-password-0123456789@127.0.0.1:5432/issta"
    assert s.public_base_url == "http://203.0.113.7:8000"
    assert s.suppliers_url == "http://127.0.0.1:8001" and s.agent_url == "http://127.0.0.1:8002"
    assert s.jobs_queue_name == "asaf-issta-jobs" and s.aws_region == "us-east-1"
    assert s.webhook_key.get_secret_value() == VALUES["WEBHOOK_KEY"]
    assert s.internal_key.get_secret_value() == VALUES["INTERNAL_KEY"]
    assert s.demo_key.get_secret_value() == VALUES["DEMO_KEY"]
    assert s.ses_verified_to == "someone@example.com"


def test_empty_optional_values_are_accepted(tmp_path, monkeypatch):
    s = load(tmp_path, monkeypatch, {k: v for k, v in VALUES.items() if k not in OPTIONAL})
    assert not s.ses_verified_to


# ---------- the script itself (checked once, here) ----------


def run(tmp_path, values, umask="022"):
    return subprocess.run(
        ["bash", "-c", f'umask {umask}; exec bash "$0" "$1"', str(SCRIPT), str(tmp_path)],
        env={"PATH": "/usr/bin:/bin", **values},
        capture_output=True,
        text=True,
    )


ENV_FILES = [".env", "services/trips-service/.env", "services/suppliers-sim/.env", "services/agent-service/.env"]


def test_every_file_is_mode_600_also_with_an_open_umask_or_an_older_open_file(tmp_path):
    older = tmp_path / "services" / "trips-service" / ".env"
    older.parent.mkdir(parents=True)
    older.write_text("OLD=1\n")
    older.chmod(0o644)
    assert run(tmp_path, VALUES, umask="000").returncode == 0
    for name in ENV_FILES:
        assert (tmp_path / name).stat().st_mode & 0o777 == 0o600, name
    assert "OLD=1" not in older.read_text()
    assert sorted(p.name for p in tmp_path.rglob(".env*")) == [".env"] * 4  # no temporary file is left


def test_the_root_file_has_only_the_database_password(tmp_path):
    assert run(tmp_path, VALUES).returncode == 0
    assert (tmp_path / ".env").read_text() == "POSTGRES_PASSWORD=pg-password-0123456789\n"


@pytest.mark.parametrize("name", [n for n in VALUES if n not in OPTIONAL])
@pytest.mark.parametrize("value", [None, ""])
def test_a_missing_required_value_is_named_and_nothing_is_written(tmp_path, name, value):
    values = {k: v for k, v in VALUES.items() if k != name}
    if value is not None:
        values[name] = value
    result = run(tmp_path, values)
    assert result.returncode != 0
    assert name in result.stderr
    assert not any(v in result.stdout + result.stderr for v in values.values() if v)
    assert not list(tmp_path.rglob(".env*"))


@pytest.mark.parametrize(
    "name, value",
    [
        ("EC2_HOST", "203.0.113.7 extra"),
        ("POSTGRES_PASSWORD", "pa@ss/word-0123456789"),
        ("WEBHOOK_KEY", "too-short"),
        ("INTERNAL_KEY", "line-one-0123456789\nAPP_ENV=local"),
        ("DEMO_KEY", "has a space 0123456789"),
        ("SES_VERIFIED_TO", "someone@example.com # note"),
        ("LANGFUSE_SECRET_KEY", "sk-$HOME"),
    ],
)
def test_an_unsafe_value_is_refused_without_printing_it(tmp_path, name, value):
    result = run(tmp_path, {**VALUES, name: value})
    assert result.returncode != 0
    assert name in result.stderr
    assert value not in result.stdout + result.stderr
    assert not list(tmp_path.rglob(".env*"))


def test_a_partial_langfuse_set_is_refused(tmp_path):
    result = run(tmp_path, {**VALUES, "LANGFUSE_HOST": ""})
    assert result.returncode != 0 and "LANGFUSE" in result.stderr


# ---------- email (step 14.5) ----------


def trips_lines(tmp_path):
    return (tmp_path / "services" / "trips-service" / ".env").read_text().splitlines()


def test_with_a_verified_address_email_is_sent_through_ses(tmp_path, monkeypatch):
    s = load(tmp_path, monkeypatch, VALUES)
    assert "EMAIL_MODE=ses" in trips_lines(tmp_path)
    assert s.email_mode == "ses"


@pytest.mark.parametrize("address", [None, ""])  # GitHub passes an unset secret as an empty value
def test_without_a_verified_address_email_is_only_stored(tmp_path, monkeypatch, address):
    values = {k: v for k, v in VALUES.items() if k != "SES_VERIFIED_TO"}
    if address is not None:
        values["SES_VERIFIED_TO"] = address
    s = load(tmp_path, monkeypatch, values)
    assert "EMAIL_MODE=store" in trips_lines(tmp_path)
    assert s.email_mode == "store"


# ---------- RAGFlow (PR 16) ----------

RAGFLOW = {
    "RAGFLOW_URL": "http://10.20.30.40:9380",
    "RAGFLOW_API_KEY": "ragflow-Test_key.0123456789",
    "RAGFLOW_DATASET_ID": "0123456789abcdef0123456789abcdef",
}


def refused(tmp_path, values):
    result = run(tmp_path, values)
    assert result.returncode != 0
    assert not list(tmp_path.rglob(".env*"))  # nothing was written
    return result.stdout + result.stderr


@pytest.mark.parametrize(
    "given",
    [
        ["RAGFLOW_URL"],
        ["RAGFLOW_API_KEY"],
        ["RAGFLOW_DATASET_ID"],
        ["RAGFLOW_URL", "RAGFLOW_API_KEY"],
        ["RAGFLOW_URL", "RAGFLOW_DATASET_ID"],
        ["RAGFLOW_API_KEY", "RAGFLOW_DATASET_ID"],
    ],
)
def test_a_partial_ragflow_set_is_refused_without_printing_a_value(tmp_path, given):
    output = refused(tmp_path, {**VALUES, **{name: RAGFLOW[name] for name in given}})
    assert "all three RAGFLOW_" in output
    assert not any(value in output for value in RAGFLOW.values())


@pytest.mark.parametrize(
    "url",
    [
        "http://203.0.113.7:9380",  # a public address
        "http://172.15.0.1:9380",  # just outside the private 172 range
        "http://172.32.0.1:9380",
        "http://193.168.0.1:9380",
        "http://127.0.0.1:9380",  # the app instance itself, not the RAGFlow machine
        "http://ragflow.example.com:9380",
        "http://10.0.0.5.example.com:9380",
        "http://10.0.0.999:9380",
        "https://10.0.0.5:9380",
        "http://10.0.0.5",  # no port
        "http://10.0.0.5:9380/api",
        "http://user@10.0.0.5:9380",
        "10.0.0.5:9380",
    ],
)
def test_a_ragflow_address_that_is_not_private_is_refused_without_printing_it(tmp_path, url):
    output = refused(tmp_path, {**VALUES, **RAGFLOW, "RAGFLOW_URL": url})
    assert "RAGFLOW_URL" in output
    assert url not in output


@pytest.mark.parametrize(
    "name, value",
    [("RAGFLOW_API_KEY", "key with space"), ("RAGFLOW_API_KEY", "key$HOME"), ("RAGFLOW_DATASET_ID", "id\nAPP_ENV=local")],
)
def test_an_unsafe_ragflow_value_is_refused_without_printing_it(tmp_path, name, value):
    output = refused(tmp_path, {**VALUES, **RAGFLOW, name: value})
    assert name in output
    assert value not in output
