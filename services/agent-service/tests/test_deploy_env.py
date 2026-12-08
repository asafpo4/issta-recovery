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
    return Settings(_env_file=tmp_path / "services" / "agent-service" / ".env")


def test_the_written_file_loads(tmp_path, monkeypatch):
    s = load(tmp_path, monkeypatch, VALUES)
    assert s.app_env == "aws" and s.sqs_endpoint_url is None
    assert s.llm_mode == "bedrock" and s.bedrock_aws_profile is None
    assert s.suppliers_url == "http://127.0.0.1:8001" and s.trips_url == "http://127.0.0.1:8000"
    assert s.internal_key.get_secret_value() == VALUES["INTERNAL_KEY"]
    assert s.jobs_queue_name == "asaf-issta-jobs" and s.aws_region == "us-east-1"
    assert s.langfuse_enabled and s.langfuse_environment == "aws"
    assert s.ragflow_url is None and s.law_passages_file is None


def test_empty_optional_values_are_accepted(tmp_path, monkeypatch):
    s = load(tmp_path, monkeypatch, {k: v for k, v in VALUES.items() if k not in OPTIONAL})
    assert not s.langfuse_enabled


# ---------- RAGFlow (PR 16) ----------

RAGFLOW = {
    "RAGFLOW_URL": "http://10.20.30.40:9380",
    "RAGFLOW_API_KEY": "ragflow-Test_key.0123456789",
    "RAGFLOW_DATASET_ID": "0123456789abcdef0123456789abcdef",
}


@pytest.mark.parametrize(
    "url",
    ["http://10.20.30.40:9380", "http://172.31.5.7:9380/", "http://172.16.0.1:80", "http://192.168.1.2:9380"],
)
def test_all_three_ragflow_values_load(tmp_path, monkeypatch, url):
    s = load(tmp_path, monkeypatch, {**VALUES, **RAGFLOW, "RAGFLOW_URL": url})
    assert s.ragflow_url == url
    assert s.ragflow_api_key.get_secret_value() == RAGFLOW["RAGFLOW_API_KEY"]
    assert s.ragflow_dataset_id == RAGFLOW["RAGFLOW_DATASET_ID"]


def test_empty_ragflow_values_mean_off(tmp_path, monkeypatch):
    # GitHub passes an unset secret as an empty value.
    s = load(tmp_path, monkeypatch, {**VALUES, **dict.fromkeys(RAGFLOW, "")})
    assert s.ragflow_url is None and s.ragflow_api_key is None and s.ragflow_dataset_id is None
