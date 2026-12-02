"""Settings for agent-service: read from environment variables and from .env."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVICE_NAME = "agent-service"
SERVICE_DIR = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=SERVICE_DIR / ".env", extra="ignore")

    app_env: Literal["local", "aws"]  # required: no default


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        problems = [f"{str(err['loc'][0]).upper()}: {err['msg']}" for err in exc.errors()]
        raise SystemExit(f"{SERVICE_NAME} cannot start. Fix .env (see .env.example):\n  " + "\n  ".join(problems))


@lru_cache
def get_settings() -> Settings:
    return load_settings()
