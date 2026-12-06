"""Tests for the model client layer (app/llm.py): no network and no AWS.

The Bedrock client is tested with a stub that behaves like boto3's bedrock-runtime client (it returns an
answer or raises the same error classes). The real boto3 client is built only to check its settings, and
it is never asked to call anything: a socket that tries to connect fails the test.
"""

import logging
import socket

import pytest
from botocore.exceptions import (
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)

from app import llm
from app.config import get_settings
from app.llm import BedrockLlm, FakeLlm, LlmError, get_llm_client

PROMPT = "SECRET-PROMPT-TEXT"
ANSWER = "SECRET-ANSWER-TEXT"
AWS_MESSAGE = "SECRET-AWS-MESSAGE"


def ok(text=ANSWER, stop="end_turn"):
    return {"output": {"message": {"role": "assistant", "content": [{"text": text}]}}, "stopReason": stop}


def client_error(code):
    return ClientError({"Error": {"Code": code, "Message": AWS_MESSAGE}}, "Converse")


def read_timeout():
    return ReadTimeoutError(endpoint_url="https://bedrock-runtime.us-east-1.amazonaws.com/model")


class StubBedrock:
    """A stand-in for the boto3 bedrock-runtime client. Each call takes the next outcome: an answer or an error."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls: list[dict] = []

    def converse(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


@pytest.fixture
def sleeps(monkeypatch):
    # The one pause before a retry is recorded, not waited for.
    recorded: list[float] = []
    return recorded


def bedrock(stub, sleeps):
    return BedrockLlm(stub, "amazon.nova-pro-v1:0", sleep=sleeps.append)


# ---------- the error ----------


def test_error_message_has_only_the_kind_and_the_detail():
    error = LlmError("access_denied", "AccessDeniedException")

    assert error.kind == "access_denied"
    assert str(error) == "model call failed: access_denied (AccessDeniedException)"
    assert PROMPT not in str(error)


def test_error_without_detail_has_only_the_kind():
    assert str(LlmError("timeout")) == "model call failed: timeout"


# ---------- the fake ----------


def test_fake_returns_the_given_text():
    assert FakeLlm(ANSWER).complete(PROMPT) == ANSWER


def test_fake_raises_the_given_error():
    with pytest.raises(LlmError) as exc:
        FakeLlm(LlmError("timeout")).complete(PROMPT)

    assert exc.value.kind == "timeout"


def test_fake_answers_a_list_one_by_one_then_raises_other():
    fake = FakeLlm([ANSWER, LlmError("bad_response"), "second"])

    assert fake.complete("1") == ANSWER
    with pytest.raises(LlmError) as exc:
        fake.complete("2")
    assert exc.value.kind == "bad_response"
    assert fake.complete("3") == "second"
    with pytest.raises(LlmError) as exc:
        fake.complete("4")
    assert exc.value.kind == "other"


def test_fake_without_a_script_is_model_unavailable():
    # LLM_MODE=fake means "the model is not there": every call fails, and the caller falls back.
    fake = FakeLlm()

    for _ in range(3):
        with pytest.raises(LlmError) as exc:
            fake.complete(PROMPT)
        assert exc.value.kind == "other"


def test_fake_records_the_prompts():
    fake = FakeLlm(ANSWER)

    fake.complete("first")
    fake.complete("second")

    assert fake.prompts == ["first", "second"]


# ---------- the factory ----------


def test_factory_fake_mode_gives_the_fake(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "fake")

    assert isinstance(get_llm_client(get_settings()), FakeLlm)


@pytest.fixture
def aws_files(tmp_path, monkeypatch):
    # A private profile file: the real ~/.aws is never read by these tests.
    config = tmp_path / "config"
    creds = tmp_path / "credentials"
    config.write_text("[profile issta-dev]\nregion = us-east-1\n")
    creds.write_text("[issta-dev]\naws_access_key_id = dummy-access\naws_secret_access_key = dummy-secret\n")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(creds))
    return config


def test_factory_bedrock_mode_gives_the_bedrock_client(monkeypatch, aws_files):
    monkeypatch.setenv("LLM_MODE", "bedrock")
    monkeypatch.setenv("BEDROCK_AWS_PROFILE", "issta-dev")

    result = get_llm_client(get_settings())

    assert isinstance(result, BedrockLlm)
    assert result.model_id == "amazon.nova-pro-v1:0"


def test_bedrock_client_has_the_region_timeouts_and_one_try(monkeypatch, aws_files):
    monkeypatch.setenv("LLM_MODE", "bedrock")
    monkeypatch.setenv("BEDROCK_AWS_PROFILE", "issta-dev")
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "15")

    client = get_llm_client(get_settings()).client

    assert client.meta.region_name == "us-east-1"
    assert client.meta.config.read_timeout == 15
    assert client.meta.config.connect_timeout == 5
    assert client.meta.config.retries["total_max_attempts"] == 1  # our single retry is the only one


def test_building_the_bedrock_client_makes_no_network_call(monkeypatch, aws_files):
    def no_network(self, *args, **kwargs):
        raise AssertionError("a socket was opened while building the client")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setenv("LLM_MODE", "bedrock")
    monkeypatch.setenv("BEDROCK_AWS_PROFILE", "issta-dev")

    assert isinstance(get_llm_client(get_settings()), BedrockLlm)


def test_factory_bedrock_mode_without_a_profile_is_a_clear_error(monkeypatch):
    settings = get_settings().model_copy(update={"llm_mode": "bedrock", "bedrock_aws_profile": None})

    with pytest.raises(ValueError) as exc:
        get_llm_client(settings)

    assert "BEDROCK_AWS_PROFILE" in str(exc.value)


def test_factory_unknown_mode_is_a_clear_error():
    settings = get_settings().model_copy(update={"llm_mode": "openai"})

    with pytest.raises(ValueError) as exc:
        get_llm_client(settings)

    assert "LLM_MODE" in str(exc.value)


# ---------- the Bedrock client with a stub ----------


def test_valid_answer_is_returned_and_the_request_is_as_planned(sleeps):
    stub = StubBedrock(ok())

    assert bedrock(stub, sleeps).complete(PROMPT) == ANSWER

    call = stub.calls[0]
    assert call["modelId"] == "amazon.nova-pro-v1:0"
    assert call["messages"] == [{"role": "user", "content": [{"text": PROMPT}]}]
    assert call["inferenceConfig"] == {"maxTokens": 1024, "temperature": 0}
    assert sleeps == []


def test_a_timeout_then_success_is_one_retry(sleeps):
    stub = StubBedrock(read_timeout(), ok())

    assert bedrock(stub, sleeps).complete(PROMPT) == ANSWER
    assert len(stub.calls) == 2
    assert len(sleeps) == 1


def test_a_connect_timeout_is_retried_too(sleeps):
    stub = StubBedrock(ConnectTimeoutError(endpoint_url="https://example.invalid"), ok())

    assert bedrock(stub, sleeps).complete(PROMPT) == ANSWER
    assert len(stub.calls) == 2


def test_a_model_timeout_is_retried_too(sleeps):
    stub = StubBedrock(client_error("ModelTimeoutException"), ok())

    assert bedrock(stub, sleeps).complete(PROMPT) == ANSWER


def test_two_timeouts_give_timeout_after_two_calls(sleeps):
    stub = StubBedrock(read_timeout(), read_timeout())

    with pytest.raises(LlmError) as exc:
        bedrock(stub, sleeps).complete(PROMPT)

    assert exc.value.kind == "timeout"
    assert len(stub.calls) == 2  # never a third call
    assert len(sleeps) == 1


def test_throttling_then_success_is_one_retry(sleeps):
    stub = StubBedrock(client_error("ThrottlingException"), ok())

    assert bedrock(stub, sleeps).complete(PROMPT) == ANSWER
    assert len(stub.calls) == 2


def test_throttling_twice_is_a_failure_after_two_calls(sleeps):
    stub = StubBedrock(client_error("ThrottlingException"), client_error("ThrottlingException"))

    with pytest.raises(LlmError) as exc:
        bedrock(stub, sleeps).complete(PROMPT)

    assert exc.value.kind == "other"
    assert len(stub.calls) == 2


def test_access_denied_is_not_retried(sleeps):
    stub = StubBedrock(client_error("AccessDeniedException"), ok())

    with pytest.raises(LlmError) as exc:
        bedrock(stub, sleeps).complete(PROMPT)

    assert exc.value.kind == "access_denied"
    assert exc.value.detail == "AccessDeniedException"
    assert len(stub.calls) == 1
    assert sleeps == []


def test_a_validation_error_is_other_and_not_retried(sleeps):
    stub = StubBedrock(client_error("ValidationException"), ok())

    with pytest.raises(LlmError) as exc:
        bedrock(stub, sleeps).complete(PROMPT)

    assert exc.value.kind == "other"
    assert len(stub.calls) == 1


def test_a_connection_error_is_other_and_not_retried(sleeps):
    stub = StubBedrock(EndpointConnectionError(endpoint_url="https://example.invalid"), ok())

    with pytest.raises(LlmError) as exc:
        bedrock(stub, sleeps).complete(PROMPT)

    assert exc.value.kind == "other"
    assert exc.value.detail == "EndpointConnectionError"
    assert len(stub.calls) == 1


@pytest.mark.parametrize(
    "response",
    [
        None,  # not a dict at all
        "a string",
        {},  # no output
        {"output": {"message": {"content": []}}, "stopReason": "end_turn"},  # no content item
        {"output": {"message": {"content": [{"toolUse": {}}]}}, "stopReason": "tool_use"},  # no text
        {"output": {"message": {"content": [{"text": 42}]}}, "stopReason": "end_turn"},  # text not a string
        {"output": {"message": {"content": [{"text": "   "}]}}, "stopReason": "end_turn"},  # blank text
        ok(stop="max_tokens"),  # cut off: the answer is not complete
    ],
    ids=["none", "string", "no-output", "no-content", "no-text", "text-not-str", "blank", "max-tokens"],
)
def test_a_malformed_answer_is_bad_response(sleeps, response):
    stub = StubBedrock(response)

    with pytest.raises(LlmError) as exc:
        bedrock(stub, sleeps).complete(PROMPT)

    assert exc.value.kind == "bad_response"
    assert len(stub.calls) == 1


# ---------- logs: kinds only ----------


def run_every_scenario(sleeps):
    scenarios = [
        StubBedrock(ok()),
        StubBedrock(read_timeout(), ok()),
        StubBedrock(read_timeout(), read_timeout()),
        StubBedrock(client_error("AccessDeniedException")),
        StubBedrock(client_error("ValidationException")),
        StubBedrock(ok(text="")),
    ]
    for stub in scenarios:
        try:
            bedrock(stub, sleeps).complete(PROMPT)
        except LlmError:
            pass
    try:
        FakeLlm(LlmError("timeout")).complete(PROMPT)
    except LlmError:
        pass


def test_logs_hold_no_prompt_no_answer_and_no_aws_message(sleeps, caplog):
    with caplog.at_level(logging.DEBUG):
        run_every_scenario(sleeps)

    text = "\n".join(record.getMessage() for record in caplog.records)
    assert PROMPT not in text
    assert ANSWER not in text
    assert AWS_MESSAGE not in text


def test_botocore_logs_stay_at_warning_or_above():
    assert logging.getLogger("botocore").level >= logging.WARNING
