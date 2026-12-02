"""Settings for suppliers-sim: read from environment variables and from .env."""

from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, SecretStr, ValidationError, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVICE_NAME = "suppliers-sim"
SERVICE_DIR = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=SERVICE_DIR / ".env", extra="ignore")

    app_env: Literal["local", "aws"]  # required: no default
    database_url: str  # required: no default
    trips_webhook_url: str  # required: no default. Where trips-service receives airline webhooks
    webhook_key: SecretStr = Field(min_length=16)  # required: no default. Shared secret, never printed

    @field_validator("database_url", "trips_webhook_url")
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
