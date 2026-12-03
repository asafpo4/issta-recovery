"""The client of agent-service (post_execute), with a mock transport: no network."""

import logging

import httpx2
import pytest

from app.agent import AGENT_READ_TIMEOUT_S, AgentError, get_agent_client, post_execute
from tests.helpers import FakeAgent

KEY = "test-internal-key-0123456789"
SECRET_BODY = "SECRET-BODY-TEXT"


def call(agent, confirm=11, releases=(12,), case_id=5):
    return post_execute(agent.client, KEY, case_id, confirm, list(releases), f"x{case_id}")


def test_request_has_the_path_headers_and_exact_json_body():
    agent = FakeAgent()

    call(agent, confirm=11, releases=(12, 13), case_id=5)

    request = agent.requests[0]
    assert request.method == "POST"
    assert request.url.path == "/internal/execute"
    assert request.headers["X-Internal-Key"] == KEY
    assert request.headers["X-Request-ID"] == "x5"
    assert agent.body() == {"case_id": 5, "confirm_hold_id": 11, "release_hold_ids": [12, 13]}


def test_a_refund_sends_a_null_confirm():
    agent = FakeAgent()

    call(agent, confirm=None, releases=(12, 13))

    assert agent.body() == {"case_id": 5, "confirm_hold_id": None, "release_hold_ids": [12, 13]}


def test_200_done_returns_nothing():
    assert call(FakeAgent()) is None


@pytest.mark.parametrize("status", [409, 502, 500, 401, 422, 404, 302])
def test_other_statuses_raise_with_only_the_status_code(status):
    agent = FakeAgent(lambda request: httpx2.Response(status, content=SECRET_BODY))

    with pytest.raises(AgentError) as info:
        call(agent)

    assert str(status) in str(info.value)
    assert SECRET_BODY not in str(info.value)


@pytest.mark.parametrize(
    "error", [httpx2.ConnectError("http://127.0.0.1:9/secret"), httpx2.ReadTimeout("http://127.0.0.1:9/secret")]
)
def test_connection_errors_raise_with_only_the_class_name(error):
    def fail(request):
        raise error

    with pytest.raises(AgentError) as info:
        call(FakeAgent(fail))

    assert type(error).__name__ in str(info.value)
    assert "127.0.0.1" not in str(info.value)
    assert info.value.__cause__ is None and info.value.__suppress_context__


@pytest.mark.parametrize(
    "content", [SECRET_BODY, '{"status": "other"}', '{"no_status": 1}', "[]", ""]
)
def test_a_200_that_is_not_done_raises(content):
    agent = FakeAgent(lambda request: httpx2.Response(200, content=content))

    with pytest.raises(AgentError) as info:
        call(agent)

    assert SECRET_BODY not in str(info.value)


def test_the_real_client_has_a_long_enough_read_timeout_and_no_redirects():
    get_agent_client.cache_clear()
    client = get_agent_client()

    assert AGENT_READ_TIMEOUT_S >= 20  # agent-service makes up to 3 supplier calls of 5 s each
    assert client.timeout.read == AGENT_READ_TIMEOUT_S
    assert client.timeout.connect <= 5
    assert client.follow_redirects is False
    assert str(client.base_url).startswith("http://127.0.0.1:9")
    get_agent_client.cache_clear()


def test_no_url_key_or_body_in_any_log_line(caplog):
    agent = FakeAgent(lambda request: httpx2.Response(500, content=SECRET_BODY))
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(AgentError):
            call(agent)

    text = "\n".join(record.getMessage() for record in caplog.records)
    for forbidden in (SECRET_BODY, "127.0.0.1", KEY):
        assert forbidden not in text
