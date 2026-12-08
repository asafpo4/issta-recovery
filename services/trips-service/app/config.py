"""Settings for trips-service: read from environment variables and from .env."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from urllib.parse import urlparse

from pydantic import Field, SecretStr, ValidationError, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVICE_NAME = "trips-service"
SERVICE_DIR = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=SERVICE_DIR / ".env", extra="ignore")

    app_env: Literal["local", "aws"]  # required: no default
    database_url: str  # required: no default
    suppliers_url: str  # required: no default. Where suppliers-sim runs
    ses_verified_to: str | None = None  # optional: the verified address used by the seed
    sqs_endpoint_url: str | None  # required name; empty on AWS, the moto address under local
    jobs_queue_name: str  # required: no default
    aws_region: str  # required: no default
    webhook_key: SecretStr = Field(min_length=16)  # required: no default. Shared secret, never printed
    internal_key: SecretStr = Field(min_length=16)  # required: no default. agent-service sends it, never printed
    public_base_url: str  # required: no default. The start of the offer links in the notifications
    agent_url: str  # required: no default. Where agent-service runs (it runs the traveler's choice)

    timer_interval_seconds: int = Field(300, ge=0)  # how often the timers run; 0 switches them off
    # The password of the demo page outside local, never printed. Without it the demo page does not exist there.
    demo_key: SecretStr | None = Field(None, min_length=16)
    # "store": notifications are only saved. "ses": they are also emailed, to ses_verified_to only (AWS only).
    email_mode: Literal["store", "ses"] = "store"
    email_interval_seconds: int = Field(10, ge=0)  # how often new notifications are handled; 0 switches it off

    @field_validator("demo_key", mode="before")
    @classmethod
    def empty_demo_key_means_not_set(cls, value):
        return None if value == "" else value

    @field_validator("email_mode")
    @classmethod
    def ses_needs_aws_and_an_address(cls, value: str, info: ValidationInfo) -> str:
        # A local run must never send mail, and without an address there is nobody to send to.
        if value == "ses":
            if info.data.get("app_env") != "aws":
                raise ValueError("ses is allowed only with APP_ENV=aws")
            if not (info.data.get("ses_verified_to") or "").strip():
                raise ValueError("ses needs SES_VERIFIED_TO")
        return value

    @field_validator("sqs_endpoint_url")
    @classmethod
    def sqs_endpoint_must_match_app_env(cls, value: str | None, info: ValidationInfo) -> str | None:
        # An empty value means "no endpoint": the real AWS queue (M3).
        value = value or None
        app_env = info.data.get("app_env")
        # Under local the endpoint must be moto on 127.0.0.1, so a local run never reaches real AWS.
        if app_env == "local" and (value is None or urlparse(value).hostname != "127.0.0.1"):
            raise ValueError("with APP_ENV=local it must be http://127.0.0.1:<port> (the moto server)")
        # On AWS the endpoint must be empty, so the code never points at a fake queue.
        if app_env == "aws" and value is not None:
            raise ValueError("with APP_ENV=aws it must be empty (real SQS)")
        return value

    @field_validator("database_url", "suppliers_url", "public_base_url", "agent_url")
    @classmethod
    def local_hosts_must_be_on_this_machine(cls, value: str, info: ValidationInfo) -> str:
        # Under APP_ENV=local only 127.0.0.1 is allowed (not "localhost"), so a
        # local run can never reach another database or server by mistake.
        if info.data.get("app_env") == "local" and urlparse(value).hostname != "127.0.0.1":
            raise ValueError("with APP_ENV=local the host must be 127.0.0.1")
        return value


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        problems = [f"{str(err['loc'][0]).upper()}: {err['msg']}" for err in exc.errors()]
        raise SystemExit(f"{SERVICE_NAME} cannot start. Fix .env (see .env.example):\n  " + "\n  ".join(problems))


@lru_cache
def get_settings() -> Settings:
    return load_settings()
