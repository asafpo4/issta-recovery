"""The model client: asks the model one question and returns its text answer. Step 6.1: nothing calls it yet.

Two implementations behind one method:
  FakeLlm     scripted answers, for tests, and for LLM_MODE=fake (no script = the model is unavailable)
  BedrockLlm  Amazon Bedrock through boto3 converse, for LLM_MODE=bedrock

Every failure is an LlmError with one of four kinds: timeout, access_denied, bad_response, other.
The message and the logs carry the kind and at most an AWS error code, never the prompt, the answer
or an AWS error message (those can contain the prompt).
"""

import logging
import time
from typing import Literal, Protocol, Union

import boto3
from botocore.config import Config
from botocore.exceptions import (
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)

from app.config import Settings

logger = logging.getLogger(__name__)
# botocore logs every request at DEBUG, parameters included: those hold the prompt. Keep it out of the logs.
logging.getLogger("botocore").setLevel(logging.WARNING)

ErrorKind = Literal["timeout", "access_denied", "bad_response", "other"]

MAX_TOKENS = 1024  # one short answer: the allocation is a small list
TEMPERATURE = 0  # the same question gives the same answer
CONNECT_TIMEOUT_SECONDS = 5
RETRY_PAUSE_SECONDS = 1.0
TIMEOUT_CODES = {"ModelTimeoutException"}
THROTTLE_CODES = {"ThrottlingException"}


class LlmError(Exception):
    """The model did not give a usable answer. kind says why; detail is an AWS error code or a class name."""

    def __init__(self, kind: ErrorKind, detail: str = ""):
        self.kind = kind
        self.detail = detail
        text = f"model call failed: {kind}"
        if detail:
            text += f" ({detail})"
        super().__init__(text)


class _Transient(LlmError):
    """A timeout or a throttling: one retry may help. Only used inside BedrockLlm, never raised outside it."""


class LlmClient(Protocol):
    def complete(self, prompt: str) -> str: ...


Scripted = Union[str, LlmError]


class FakeLlm:
    """A scripted model. A single value answers every call; a list answers one per call, in order.
    With no script it always fails with "other": the model is unavailable, and the caller falls back.
    """

    def __init__(self, script: Scripted | list[Scripted] | None = None):
        self.prompts: list[str] = []  # the prompts it was asked, for tests
        self._repeat = script is not None and not isinstance(script, list)
        if script is None:
            self._items: list[Scripted] = []
        elif isinstance(script, list):
            self._items = list(script)
        else:
            self._items = [script]

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if self._repeat:
            item = self._items[0]
        elif self._items:
            item = self._items.pop(0)
        else:
            raise LlmError("other", "no scripted answer left")
        if isinstance(item, LlmError):
            raise item
        return item


class BedrockLlm:
    """Calls Amazon Bedrock with the Converse API. Retries once, after a pause, on a timeout or throttling only."""

    def __init__(self, client, model_id: str, sleep=time.sleep):
        self.client = client  # a boto3 bedrock-runtime client (a test passes a stub)
        self.model_id = model_id
        self._sleep = sleep

    def complete(self, prompt: str) -> str:
        try:
            response = self._call_with_one_retry(prompt)
            return _answer_text(response)
        except LlmError as exc:
            logger.warning("model call failed: %s (%s)", exc.kind, exc.detail)
            raise

    def _call_with_one_retry(self, prompt: str) -> object:
        try:
            return self._call(prompt)
        except _Transient as first:
            logger.warning("model call will be retried once: %s", first.detail)
            self._sleep(RETRY_PAUSE_SECONDS)
        try:
            return self._call(prompt)
        except _Transient as second:
            raise LlmError(second.kind, second.detail) from None

    def _call(self, prompt: str) -> object:
        try:
            return self.client.converse(
                modelId=self.model_id,
                messages=[{"role": "user", "content": [{"text": prompt}]}],
                inferenceConfig={"maxTokens": MAX_TOKENS, "temperature": TEMPERATURE},
            )
        except (ReadTimeoutError, ConnectTimeoutError) as exc:
            raise _Transient("timeout", type(exc).__name__) from None
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "") or "ClientError"
            if code in TIMEOUT_CODES:
                raise _Transient("timeout", code) from None
            if code in THROTTLE_CODES:
                raise _Transient("other", code) from None
            if code == "AccessDeniedException":
                raise LlmError("access_denied", code) from None
            raise LlmError("other", code) from None
        except EndpointConnectionError as exc:
            raise LlmError("other", type(exc).__name__) from None
        except Exception as exc:  # anything else is "other": only the class name leaves this function
            raise LlmError("other", type(exc).__name__) from None


def _answer_text(response: object) -> str:
    """The text of the first content item. A missing, blank, non-text or cut-off answer is bad_response."""
    if not isinstance(response, dict) or response.get("stopReason") == "max_tokens":
        raise LlmError("bad_response")
    try:
        text = response["output"]["message"]["content"][0]["text"]
    except (KeyError, IndexError, TypeError):
        raise LlmError("bad_response") from None
    if not isinstance(text, str) or not text.strip():
        raise LlmError("bad_response")
    return text


def _bedrock_runtime(settings: Settings):
    """A boto3 bedrock-runtime client. Building it makes no network call."""
    if settings.app_env == "local" and not settings.bedrock_aws_profile:
        raise ValueError("BEDROCK_AWS_PROFILE must be set for LLM_MODE=bedrock under APP_ENV=local")
    # Local: the named profile only. AWS: profile None, so boto3 uses the instance role.
    session = boto3.Session(profile_name=settings.bedrock_aws_profile, region_name=settings.bedrock_region)
    return session.client(
        "bedrock-runtime",
        config=Config(
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
            read_timeout=settings.llm_timeout_seconds,
            retries={"total_max_attempts": 1},  # our one retry is the only retry
        ),
    )


def get_llm_client(settings: Settings) -> LlmClient:
    """The implementation chosen by LLM_MODE."""
    if settings.llm_mode == "fake":
        return FakeLlm()
    if settings.llm_mode == "bedrock":
        return BedrockLlm(_bedrock_runtime(settings), settings.bedrock_model_id)
    raise ValueError(f"LLM_MODE must be fake or bedrock, not {settings.llm_mode!r}")
