"""Settings for agent-service: read from environment variables and from .env."""

import ipaddress
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

from urllib.parse import urlparse

from pydantic import Field, SecretStr, ValidationError, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVICE_NAME = "agent-service"
SERVICE_DIR = Path(__file__).resolve().parents[1]
LANGFUSE_ENVIRONMENT = re.compile(r"[a-z0-9_-]{1,40}")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=SERVICE_DIR / ".env", extra="ignore")

    app_env: Literal["local", "aws"]  # required: no default
    suppliers_url: str  # required: no default. Where suppliers-sim runs
    trips_url: str  # required: no default. Where trips-service runs
    internal_key: SecretStr = Field(min_length=16)  # required: no default. Sent to trips-service, never printed
    # The model settings. The defaults keep the running system on the fake model (nothing reaches AWS).
    llm_mode: Literal["fake", "bedrock"] = "fake"
    bedrock_model_id: str = Field("amazon.nova-pro-v1:0", min_length=1)
    bedrock_region: str = Field("us-east-1", min_length=1)
    llm_timeout_seconds: int = Field(15, ge=1, le=120)  # one call; the Bedrock client tries at most twice
    # Local runs name the AWS profile (never the default chain); AWS uses the instance role, so it stays empty.
    bedrock_aws_profile: str | None = Field(None, validate_default=True)
    # Law passages for the explanation (step 7.3). All optional: with none set, every case gets the fixed template.
    # The key and the dataset come BEFORE the URL, because the URL validator checks that the three are set together.
    ragflow_api_key: SecretStr | None = None  # never printed
    ragflow_dataset_id: str | None = None
    ragflow_url: str | None = Field(None, validate_default=True)
    ragflow_timeout_seconds: int = Field(5, ge=1, le=30)
    law_passages_file: Path | None = Field(None, validate_default=True)  # a local file, for a run on the laptop only
    explain_budget_seconds: int = Field(15, ge=5, le=60)  # no new model call for explanations after this time
    # Langfuse tracing (step 6.5). All optional: with none of the three connection values set, tracing is off.
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None  # never printed
    langfuse_host: str | None = Field(None, validate_default=True)  # checked last: it also checks the other two
    langfuse_tracing_environment: str | None = None
    sqs_endpoint_url: str | None  # required name; empty on AWS, the moto address under local
    jobs_queue_name: str  # required: no default
    aws_region: str  # required: no default

    @field_validator("suppliers_url", "trips_url")
    @classmethod
    def local_hosts_must_be_on_this_machine(cls, value: str, info: ValidationInfo) -> str:
        # Under APP_ENV=local only 127.0.0.1 is allowed (not "localhost"), so a
        # local run can never reach another server by mistake.
        if info.data.get("app_env") == "local" and urlparse(value).hostname != "127.0.0.1":
            raise ValueError("with APP_ENV=local the host must be 127.0.0.1")
        return value

    @field_validator("bedrock_aws_profile")
    @classmethod
    def bedrock_profile_must_match_app_env(cls, value: str | None, info: ValidationInfo) -> str | None:
        # Only checked in bedrock mode: fake mode never reads the profile.
        value = value or None  # an empty value means "no profile"
        if info.data.get("llm_mode") != "bedrock":
            return value
        app_env = info.data.get("app_env")
        if app_env == "local" and value is None:
            raise ValueError("with LLM_MODE=bedrock and APP_ENV=local it must name your AWS profile")
        if app_env == "aws" and value is not None:
            raise ValueError("with APP_ENV=aws it must be empty (the instance role is used)")
        return value

    @field_validator("ragflow_api_key", "ragflow_dataset_id", "ragflow_url", "law_passages_file", mode="before")
    @classmethod
    def rag_empty_means_not_set(cls, value):
        # An empty value (as in .env.example) means "not set".
        return None if value == "" else value

    @field_validator("ragflow_url")
    @classmethod
    def ragflow_connection_is_all_or_nothing(cls, value: str | None, info: ValidationInfo) -> str | None:
        # Declared after the key and the dataset, so info.data already has them. The messages never hold a value.
        has_key, has_dataset = bool(info.data.get("ragflow_api_key")), bool(info.data.get("ragflow_dataset_id"))
        together = "set all of RAGFLOW_URL, RAGFLOW_API_KEY and RAGFLOW_DATASET_ID, or none of them"
        if value is None:
            if has_key or has_dataset:
                raise ValueError(together)
            return None
        if not (has_key and has_dataset):
            raise ValueError(together)
        host, scheme = cls._ragflow_host_and_scheme(value)
        if info.data.get("app_env") == "local":
            if host != "127.0.0.1":
                raise ValueError("with APP_ENV=local the host must be 127.0.0.1")
        elif scheme == "http" and not cls._is_private_ip(host):
            # The key travels in a header: plain http only inside the private network.
            raise ValueError("plain http is allowed only for a private IP address; use https")
        return value

    @staticmethod
    def _ragflow_host_and_scheme(value: str) -> tuple[str, str]:
        try:
            parts = urlparse(value)
            host, _ = parts.hostname, parts.port  # reading the port checks it
        except ValueError:
            raise ValueError("must be an http(s) URL such as http://10.0.1.5:9380") from None
        if parts.scheme not in ("http", "https") or not host:
            raise ValueError("must be an http(s) URL such as http://10.0.1.5:9380")
        if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
            raise ValueError("must have no user, password, query or fragment")
        return host, parts.scheme

    @staticmethod
    def _is_private_ip(host: str) -> bool:
        try:
            return ipaddress.ip_address(host).is_private
        except ValueError:
            return False  # a name, not an IP address

    @field_validator("law_passages_file")
    @classmethod
    def law_file_is_for_local_runs_without_ragflow(cls, value: Path | None, info: ValidationInfo) -> Path | None:
        if value is None:
            return None
        if info.data.get("app_env") != "local":
            raise ValueError("is allowed only with APP_ENV=local")
        if info.data.get("ragflow_url") is not None:
            raise ValueError("cannot be set together with RAGFLOW_URL")
        return value

    @field_validator("langfuse_public_key", "langfuse_secret_key", "langfuse_tracing_environment", mode="before")
    @classmethod
    def langfuse_empty_means_not_set(cls, value):
        # An empty value (as in .env.example) means "not set".
        return None if value == "" else value

    @field_validator("langfuse_tracing_environment")
    @classmethod
    def langfuse_environment_must_fit_langfuse(cls, value: str | None) -> str | None:
        # Langfuse accepts lowercase letters, digits, "-" and "_", at most 40 characters, not starting with "langfuse".
        if value is not None and not (LANGFUSE_ENVIRONMENT.fullmatch(value) and not value.startswith("langfuse")):
            raise ValueError("use 1 to 40 characters of a-z, 0-9, - and _, not starting with 'langfuse'")
        return value

    @field_validator("langfuse_host", mode="before")
    @classmethod
    def langfuse_empty_host_means_not_set(cls, value):
        return None if value == "" else value

    @field_validator("langfuse_host")
    @classmethod
    def langfuse_connection_is_all_or_nothing(cls, value: str | None, info: ValidationInfo) -> str | None:
        # Declared after the two keys, so info.data already has them. The messages never hold a value.
        has_all = bool(info.data.get("langfuse_public_key")) and bool(info.data.get("langfuse_secret_key"))
        has_any = bool(info.data.get("langfuse_public_key")) or bool(info.data.get("langfuse_secret_key"))
        if value is None:
            if has_any:
                raise ValueError("set all of LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY and LANGFUSE_HOST, or none of them")
            return None
        if not has_all:
            raise ValueError("set all of LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY and LANGFUSE_HOST, or none of them")
        parts = urlparse(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("must be an http(s) URL such as https://us.cloud.langfuse.com")
        # The secret key travels in a header: plain http only for a Langfuse running on this machine.
        if parts.scheme == "http" and parts.hostname != "127.0.0.1":
            raise ValueError("plain http is allowed only for 127.0.0.1; use https")
        return value

    @property
    def langfuse_enabled(self) -> bool:
        # The validators guarantee that the three are set together.
        return self.langfuse_host is not None

    @property
    def langfuse_environment(self) -> str:
        return self.langfuse_tracing_environment or self.app_env

    @field_validator("sqs_endpoint_url")
    @classmethod
    def sqs_endpoint_must_match_app_env(cls, value: str | None, info: ValidationInfo) -> str | None:
        # An empty value means "no endpoint": the real AWS queue (M3).
        value = value or None
        app_env = info.data.get("app_env")
        # Under local the endpoint must be moto on 127.0.0.1 (not "localhost"), so a local run never reaches real AWS.
        if app_env == "local" and (value is None or urlparse(value).hostname != "127.0.0.1"):
            raise ValueError("with APP_ENV=local it must be http://127.0.0.1:<port> (the moto server)")
        # On AWS the endpoint must be empty, so the code never points at a fake queue.
        if app_env == "aws" and value is not None:
            raise ValueError("with APP_ENV=aws it must be empty (real SQS)")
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
