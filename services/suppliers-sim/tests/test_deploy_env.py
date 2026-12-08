"""The .env file that deploy/write_env.sh writes for this service (step 13.3): its settings must load from it."""

import subprocess
from pathlib import Path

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
    return Settings(_env_file=tmp_path / "services" / "suppliers-sim" / ".env")


def test_the_written_file_loads(tmp_path, monkeypatch):
    s = load(tmp_path, monkeypatch, VALUES)
    assert s.app_env == "aws"
    assert s.database_url == "postgresql://issta:pg-password-0123456789@127.0.0.1:5432/issta"
    assert s.trips_webhook_url == "http://127.0.0.1:8000/webhooks/airline"
    assert s.webhook_key.get_secret_value() == VALUES["WEBHOOK_KEY"]


def test_empty_optional_values_are_accepted(tmp_path, monkeypatch):
    assert load(tmp_path, monkeypatch, {k: v for k, v in VALUES.items() if k not in OPTIONAL}).app_env == "aws"
