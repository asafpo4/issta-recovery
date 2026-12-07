"""Langfuse tracing (6.5), the module app/tracing.py on its own: no graph yet, no network.

Spans go to an in-memory exporter (see tracing_helpers.py). The tracer must be OFF by default, must never
break or change a job, and must send only what the allow-lists in app/tracing.py name.
"""

import json
import logging
from types import SimpleNamespace

import pytest
from botocore.awsrequest import AWSResponse
from langfuse import Langfuse
from opentelemetry import trace as otel_trace

from app import tracing
from app.config import get_settings
from app.llm import BedrockLlm, FakeLlm, LlmError
from app.suppliers import SupplierError
from app.tracing import NULL_TRACER, LangfuseTracer, get_tracer
from test_handler import case, job
from tracing_helpers import (
    SECRET_KEY,
    attr,
    everything_exported,
    input_of,
    make_traced,
    output_of,
    traced,  # noqa: F401  (a fixture, imported so pytest finds it)
)


# ------------------------------------------------------------------ off by default
def test_the_null_tracer_changes_nothing():
    def node(state):
        return {}

    llm = FakeLlm("x")
    the_job = job([case(1, 2)])

    assert NULL_TRACER.wrap_node("rank", node) is node
    assert NULL_TRACER.wrap_llm(llm) is llm
    with NULL_TRACER.job_run(the_job) as run:
        run.finish({"choice": None})
    NULL_TRACER.shutdown()


def test_a_job_error_passes_through_the_null_tracer_unchanged():
    error = SupplierError("boom")

    with pytest.raises(SupplierError) as exc:
        with NULL_TRACER.job_run(job([case(1, 2)])):
            raise error

    assert exc.value is error


def test_settings_without_keys_give_the_null_tracer_and_never_build_a_client(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("Langfuse must not be built when tracing is off")

    monkeypatch.setattr(tracing, "Langfuse", refuse)

    assert get_tracer(get_settings()) is NULL_TRACER


def test_settings_with_keys_build_one_client_with_explicit_values(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test-public")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", SECRET_KEY)
    monkeypatch.setenv("LANGFUSE_HOST", "https://us.cloud.langfuse.com")
    monkeypatch.setenv("LANGFUSE_TRACING_ENVIRONMENT", "dev")
    get_settings.cache_clear()
    calls = []

    class Recorder:
        def __init__(self, **kwargs):
            calls.append(kwargs)

    monkeypatch.setattr(tracing, "Langfuse", Recorder)

    tracer = get_tracer(get_settings())

    assert isinstance(tracer, LangfuseTracer)
    assert len(calls) == 1
    # The values are passed explicitly (a plain string for the secret), so the SDK never reads os.environ.
    assert calls[0]["public_key"] == "pk-lf-test-public"
    assert calls[0]["secret_key"] == SECRET_KEY
    assert calls[0]["base_url"] == "https://us.cloud.langfuse.com"
    assert calls[0]["environment"] == "dev"


def test_a_client_that_cannot_be_built_gives_the_null_tracer_and_one_warning(monkeypatch, caplog):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test-public")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", SECRET_KEY)
    monkeypatch.setenv("LANGFUSE_HOST", "https://us.cloud.langfuse.com")
    get_settings.cache_clear()

    def broken(**kwargs):
        raise RuntimeError(f"cannot build with {SECRET_KEY}")

    monkeypatch.setattr(tracing, "Langfuse", broken)
    caplog.set_level(logging.INFO)

    assert get_tracer(get_settings()) is NULL_TRACER
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "RuntimeError" in text
    assert SECRET_KEY not in text


# ------------------------------------------------------------------ the allow-lists (pure functions)
SENTINEL_BOOKING = 987654
SENTINEL_PRICE = "123456.78"


def sentinel_job():
    cases = [case(1, 2), case(2, 3, leg="return"), case(3, 1, status="CONTACT")]
    for entry in cases:
        entry["booking_id"] = SENTINEL_BOOKING + entry["case_id"]
        entry["package_price"] = SENTINEL_PRICE
    return job(cases)


def test_summarize_job_has_exactly_the_planned_fields():
    summary = tracing.summarize_job(sentinel_job())

    assert summary == {
        "disruption_id": 3,
        "flight_number": "565",
        "direction": "D",
        "airport_code": "ATH",
        "scheduled_time": "2026-12-03T16:20:00Z",
        "notice_at": "2026-11-30T16:20:00Z",
        "open_cases": 2,
        "contact_cases": 1,
        "passengers": 6,
    }


def make_state():
    the_job = sentinel_job()
    open_cases = [c for c in the_job.cases if c.status == "OPEN"]
    contact = [c for c in the_job.cases if c.status == "CONTACT"]
    option = SimpleNamespace(candidate="a candidate with a flight", hold_id=1)
    return {
        "job": the_job,
        "open_cases": open_cases,
        "contact_cases": contact,
        "blocks": [object(), object(), object()],
        "ranked": {1: [object(), object()], 2: [object()]},
        "amounts_known": True,
        "choice": SimpleNamespace(
            source="fallback",
            reason="llm_error:other",
            attempts=1,
            allocation=SimpleNamespace(cases=[SimpleNamespace(options=[1, 2]), SimpleNamespace(options=[])]),
        ),
        "held": SimpleNamespace(cases=[SimpleNamespace(options=(option, option)), SimpleNamespace(options=())]),
    }


EXPECTED_KEYS = {
    "split_cases": ({"cases"}, {"open", "contact"}),
    "post_contact": ({"contact"}, {"posted"}),
    "compute_amounts": ({"open", "airport_code"}, {"amounts_known"}),
    "post_no_offers": ({"open"}, {"posted"}),
    "search_blocks": ({"open"}, {"blocks"}),
    "rank": ({"open", "blocks"}, {"candidates_per_case"}),
    "choose": ({"cases", "candidates"}, {"source", "reason", "attempts", "cases_with_option"}),
    "hold": ({"cases_with_option"}, {"holds", "cases_without_option"}),
    "post_offers": ({"cases"}, {"posted", "offers_total"}),
}


@pytest.mark.parametrize("name", sorted(EXPECTED_KEYS))
def test_every_node_summary_has_exactly_its_allow_listed_keys(name):
    state = make_state()
    wanted_in, wanted_out = EXPECTED_KEYS[name]

    assert set(tracing.summarize_node_input(name, state)) == wanted_in
    # The output of a node is what the node returns: the same state keys serve as a stand-in for it here.
    assert set(tracing.summarize_node_output(name, state)) == wanted_out


def test_the_summaries_hold_the_planned_numbers():
    state = make_state()

    assert tracing.summarize_node_input("split_cases", state) == {"cases": 3}
    assert tracing.summarize_node_output("split_cases", state) == {"open": 2, "contact": 1}
    assert tracing.summarize_node_output("rank", state) == {"candidates_per_case": {"1": 2, "2": 1}}
    assert tracing.summarize_node_input("choose", state) == {"cases": 2, "candidates": 3}
    assert tracing.summarize_node_output("choose", state) == {
        "source": "fallback", "reason": "llm_error:other", "attempts": 1, "cases_with_option": 1}
    assert tracing.summarize_node_input("hold", state) == {"cases_with_option": 1}
    assert tracing.summarize_node_output("hold", state) == {"holds": 2, "cases_without_option": 1}
    # offers_total = the held alternatives plus one refund per case
    assert tracing.summarize_node_output("post_offers", state) == {"posted": 2, "offers_total": 4}


def test_a_model_choice_has_reason_none():
    state = make_state()
    state["choice"].source, state["choice"].reason = "model", None

    assert tracing.summarize_node_output("choose", state)["reason"] == "none"


def test_an_unknown_node_summarizes_to_nothing():
    state = make_state()

    assert tracing.summarize_node_input("something_new", state) == {}
    assert tracing.summarize_node_output("something_new", state) == {}


def test_no_summary_holds_a_booking_id_or_a_price():
    state = make_state()
    texts = [json.dumps(tracing.summarize_job(state["job"]))]
    for name in EXPECTED_KEYS:
        texts.append(json.dumps(tracing.summarize_node_input(name, state)))
        texts.append(json.dumps(tracing.summarize_node_output(name, state)))
    text = " ".join(texts)

    assert str(SENTINEL_BOOKING) not in text
    assert SENTINEL_PRICE not in text
    assert "booking" not in text and "price" not in text


# ------------------------------------------------------------------ one wrapped node
def test_a_wrapped_node_returns_what_the_node_returns_and_records_a_span(traced):
    state = make_state()

    def rank(state):
        return {"ranked": state["ranked"]}

    result = traced.tracer.wrap_node("rank", rank)(state)

    assert result == {"ranked": state["ranked"]}
    span = traced.named("rank")
    assert attr(span, "langfuse.observation.type") == "span"
    assert input_of(span) == {"open": 2, "blocks": 3}
    assert output_of(span) == {"candidates_per_case": {"1": 2, "2": 1}}


def test_a_node_that_raises_leaves_unchanged_and_the_span_has_only_the_class_name(traced):
    error = SupplierError("PRIVATE-TEXT-OF-THE-ERROR")

    def hold(state):
        raise error

    with pytest.raises(SupplierError) as exc:
        traced.tracer.wrap_node("hold", hold)(make_state())

    assert exc.value is error
    spans = traced.spans()
    span = [s for s in spans if s.name == "hold"][0]
    assert attr(span, "langfuse.observation.level") == "ERROR"
    assert attr(span, "langfuse.observation.status_message") == "SupplierError"
    assert [e.name for e in span.events] == []  # no "exception" event: it would carry the message and a stack trace
    text = everything_exported(spans)
    assert "PRIVATE-TEXT-OF-THE-ERROR" not in text
    assert "Traceback" not in text


def test_a_failing_summary_does_not_stop_the_node_and_gives_one_warning(traced, monkeypatch, caplog):
    def broken(name, state):
        raise KeyError("PRIVATE")

    monkeypatch.setattr(tracing, "summarize_node_input", broken)
    caplog.set_level(logging.INFO)

    result = traced.tracer.wrap_node("rank", lambda state: {"x": 1})(make_state())

    assert result == {"x": 1}
    messages = [r.getMessage() for r in caplog.records]
    assert any("KeyError" in m for m in messages)
    assert not any("PRIVATE" in m for m in messages)


def test_a_failing_output_summary_does_not_change_the_result(traced, monkeypatch):
    def broken(name, state):
        raise ValueError("x")

    monkeypatch.setattr(tracing, "summarize_node_output", broken)

    assert traced.tracer.wrap_node("rank", lambda state: {"x": 1})(make_state()) == {"x": 1}


def test_a_client_that_cannot_start_a_span_does_not_stop_the_node(traced, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("langfuse is broken")

    monkeypatch.setattr(traced.client, "start_as_current_observation", broken)

    assert traced.tracer.wrap_node("rank", lambda state: {"x": 1})(make_state()) == {"x": 1}


# ------------------------------------------------------------------ the root span of a job
def test_the_root_span_has_the_trace_attributes_and_nests_the_node_spans(traced):
    the_job = sentinel_job()
    state = make_state()

    with traced.tracer.job_run(the_job):
        traced.tracer.wrap_node("split_cases", lambda s: {})(state)
        traced.tracer.wrap_node("rank", lambda s: {})(state)

    spans = traced.spans()
    root = next(s for s in spans if s.name == "disruption-job")
    assert root.parent is None
    assert input_of(root) == tracing.summarize_job(the_job)
    assert attr(root, "session.id") == "disruption-3"
    assert attr(root, "langfuse.trace.name") == "disruption-job"
    assert list(attr(root, "langfuse.trace.tags")) == ["cancellation"]
    assert attr(root, "langfuse.environment") == "test"
    assert attr(root, "langfuse.trace.metadata.disruption_id") == "3"
    assert attr(root, "langfuse.trace.metadata.job_version") == "1"
    children = [s for s in spans if s is not root]
    assert sorted(s.name for s in children) == ["rank", "split_cases"]
    assert all(s.parent.span_id == root.context.span_id for s in children)
    assert len({s.context.trace_id for s in spans}) == 1  # one trace


def test_finish_records_the_allocation_source_and_reason_on_the_root_span(traced):
    with traced.tracer.job_run(sentinel_job()) as run:
        run.finish(make_state())

    root = traced.named("disruption-job")
    assert attr(root, "langfuse.observation.metadata.allocation_source") == "fallback"
    assert attr(root, "langfuse.observation.metadata.allocation_reason") == "llm_error:other"
    assert output_of(root) == {"allocation_source": "fallback", "allocation_reason": "llm_error:other", "holds": 2}


def test_a_model_choice_is_recorded_as_model_with_reason_none(traced):
    state = make_state()
    state["choice"].source, state["choice"].reason = "model", None

    with traced.tracer.job_run(sentinel_job()) as run:
        run.finish(state)

    root = traced.named("disruption-job")
    assert attr(root, "langfuse.observation.metadata.allocation_source") == "model"
    assert attr(root, "langfuse.observation.metadata.allocation_reason") == "none"


def test_a_job_that_ended_before_choose_has_source_none(traced):
    with traced.tracer.job_run(sentinel_job()) as run:
        run.finish({"job": sentinel_job(), "open_cases": [], "contact_cases": []})

    root = traced.named("disruption-job")
    assert attr(root, "langfuse.observation.metadata.allocation_source") == "none"
    assert attr(root, "langfuse.observation.metadata.allocation_reason") == "none"
    assert output_of(root)["holds"] == 0


def test_an_error_in_the_job_leaves_unchanged_and_the_root_has_only_the_class_name(traced):
    error = SupplierError("PRIVATE-TEXT-OF-THE-ERROR")

    with pytest.raises(SupplierError) as exc:
        with traced.tracer.job_run(sentinel_job()):
            raise error

    assert exc.value is error
    spans = traced.spans()
    root = next(s for s in spans if s.name == "disruption-job")
    assert attr(root, "langfuse.observation.level") == "ERROR"
    assert attr(root, "langfuse.observation.status_message") == "SupplierError"
    assert [e.name for e in root.events] == []
    assert "PRIVATE-TEXT-OF-THE-ERROR" not in everything_exported(spans)
    assert "Traceback" not in everything_exported(spans)


def test_a_failing_finish_does_not_break_the_job(traced, monkeypatch):
    monkeypatch.setattr(tracing, "summarize_job", lambda the_job: {})
    ran = []

    with traced.tracer.job_run(sentinel_job()) as run:
        run.finish({"choice": SimpleNamespace()})  # no .source: the summary fails inside finish
        ran.append(True)

    assert ran == [True]


def test_a_client_that_cannot_start_the_root_span_still_runs_the_job(traced, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("langfuse is broken")

    monkeypatch.setattr(traced.client, "start_as_current_observation", broken)
    ran = []

    with traced.tracer.job_run(sentinel_job()) as run:
        run.finish(make_state())
        ran.append(True)

    assert ran == [True]


# ------------------------------------------------------------------ the generation (the model call)
def test_a_fake_model_call_is_a_generation_with_prompt_and_answer(traced):
    llm = traced.tracer.wrap_llm(FakeLlm('{"cases":[]}'))

    with traced.tracer.job_run(sentinel_job()):
        answer = llm.complete("the prompt text")

    assert answer == '{"cases":[]}'
    span = traced.named("allocation-model")
    assert attr(span, "langfuse.observation.type") == "generation"
    assert attr(span, "langfuse.observation.model.name") == "fake"
    # raw values: the prompt and the answer are stored as they are (the answer is JSON text, not decoded here)
    assert span.attributes["langfuse.observation.input"] == "the prompt text"
    assert span.attributes["langfuse.observation.output"] == '{"cases":[]}'
    assert attr(span, "langfuse.observation.metadata.mode") == "fake"
    assert span.attributes.get("langfuse.observation.usage_details") is None


def test_the_generation_is_a_child_of_the_current_span(traced):
    llm = traced.tracer.wrap_llm(FakeLlm("x"))

    def choose(state):
        llm.complete("p")
        return {}

    with traced.tracer.job_run(sentinel_job()):
        traced.tracer.wrap_node("choose", choose)(make_state())

    choose_span = traced.named("choose")
    assert traced.named("allocation-model").parent.span_id == choose_span.context.span_id


def test_a_long_answer_is_cut_at_4000_characters(traced):
    llm = traced.tracer.wrap_llm(FakeLlm("a" * 5000))

    assert llm.complete("p") == "a" * 5000  # the caller still gets the whole answer
    assert traced.named("allocation-model").attributes["langfuse.observation.output"] == "a" * 4000


def test_a_model_error_is_recorded_with_its_kind_and_code_only(traced):
    error = LlmError("timeout", "ModelTimeoutException")
    llm = traced.tracer.wrap_llm(FakeLlm(error))

    with pytest.raises(LlmError) as exc:
        llm.complete("p")

    assert exc.value is error
    span = traced.named("allocation-model")
    assert attr(span, "langfuse.observation.level") == "ERROR"
    assert attr(span, "langfuse.observation.status_message") == "model call failed: timeout (ModelTimeoutException)"
    assert [e.name for e in span.events] == []


def test_another_error_from_the_model_client_is_recorded_as_its_class_name(traced):
    class Broken:
        def complete(self, prompt):
            raise RuntimeError("PRIVATE-TEXT-OF-THE-ERROR")

    llm = traced.tracer.wrap_llm(Broken())

    with pytest.raises(RuntimeError):
        llm.complete("p")

    spans = traced.spans()
    assert attr(spans[0], "langfuse.observation.status_message") == "RuntimeError"
    assert "PRIVATE-TEXT-OF-THE-ERROR" not in everything_exported(spans)


def test_a_client_that_cannot_start_the_generation_still_gets_the_answer(traced, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("langfuse is broken")

    monkeypatch.setattr(traced.client, "start_as_current_observation", broken)

    assert traced.tracer.wrap_llm(FakeLlm("answer")).complete("p") == "answer"


# ------------------------------------------------------------------ token usage from a Bedrock response
def converse_body(text="hi", usage=None):
    body = {"output": {"message": {"role": "assistant", "content": [{"text": text}]}}, "stopReason": "end_turn",
            "metrics": {"latencyMs": 5}}
    if usage is not None:
        body["usage"] = usage
    return json.dumps(body).encode()


class _Raw:
    def __init__(self, body):
        self._body = body

    def stream(self, *args, **kwargs):
        return iter([self._body])

    def read(self, *args, **kwargs):
        return self._body


def bedrock_with_replies(replies):
    """A real BedrockLlm on a real boto3 client whose HTTP answers are scripted (no network, no AWS)."""
    import boto3
    from botocore.config import Config

    client = boto3.client("bedrock-runtime", region_name="us-east-1", aws_access_key_id="x",
                          aws_secret_access_key="y", config=Config(retries={"total_max_attempts": 1}))
    queue = list(replies)

    def fake_send(request, **kwargs):
        status, headers, body = queue.pop(0)
        return AWSResponse(request.url, status, {"content-type": "application/json", **headers}, _Raw(body))

    client.meta.events.register("before-send.bedrock-runtime.Converse", fake_send)
    return BedrockLlm(client, "amazon.nova-pro-v1:0", sleep=lambda seconds: None)


def test_bedrock_usage_is_recorded_on_the_generation(traced):
    inner = bedrock_with_replies([(200, {}, converse_body("the answer", {"inputTokens": 11, "outputTokens": 3,
                                                                          "totalTokens": 14}))])
    llm = traced.tracer.wrap_llm(inner)

    assert llm.complete("the prompt") == "the answer"

    span = traced.named("allocation-model")
    assert attr(span, "langfuse.observation.model.name") == "amazon.nova-pro-v1:0"
    assert attr(span, "langfuse.observation.metadata.mode") == "bedrock"
    assert attr(span, "langfuse.observation.usage_details") == {"input": 11, "output": 3, "total": 14}


def test_usage_comes_from_the_successful_try_after_a_throttling(traced):
    inner = bedrock_with_replies([
        (429, {"x-amzn-errortype": "ThrottlingException"}, json.dumps({"message": "slow down"}).encode()),
        (200, {}, converse_body("ok", {"inputTokens": 5, "outputTokens": 2, "totalTokens": 7})),
    ])
    llm = traced.tracer.wrap_llm(inner)

    assert llm.complete("p") == "ok"

    assert attr(traced.named("allocation-model"), "langfuse.observation.usage_details") == {
        "input": 5, "output": 2, "total": 7}


@pytest.mark.parametrize("usage", [None, {}])
def test_a_response_without_usage_is_not_an_error(traced, usage):
    inner = bedrock_with_replies([(200, {}, converse_body("ok", usage))])
    llm = traced.tracer.wrap_llm(inner)

    assert llm.complete("p") == "ok"

    assert traced.named("allocation-model").attributes.get("langfuse.observation.usage_details") is None


@pytest.mark.parametrize(
    "parsed",
    [
        None,
        "text",
        {},
        {"usage": "many"},
        {"usage": {"inputTokens": "many", "outputTokens": 1}},
        {"usage": {"inputTokens": True, "outputTokens": 1}},  # a bool is not a count
        {"usage": {"inputTokens": 1}},
        {"usage": {"inputTokens": -1, "outputTokens": 1}},
    ],
)
def test_the_usage_hook_ignores_anything_that_is_not_two_counts(traced, parsed):
    # Called directly: botocore itself turns most odd values into numbers or refuses them before the hook runs.
    llm = traced.tracer.wrap_llm(FakeLlm("x"))

    with traced.client.start_as_current_observation(name="allocation-model", as_type="generation"):
        llm._on_after_call(parsed=parsed)  # must not raise

    assert traced.named("allocation-model").attributes.get("langfuse.observation.usage_details") is None


def test_a_missing_total_is_the_sum(traced):
    llm = traced.tracer.wrap_llm(FakeLlm("x"))

    with traced.client.start_as_current_observation(name="allocation-model", as_type="generation"):
        llm._on_after_call(parsed={"usage": {"inputTokens": 4, "outputTokens": 6}})

    assert attr(traced.named("allocation-model"), "langfuse.observation.usage_details") == {
        "input": 4, "output": 6, "total": 10}


def test_wrapping_a_fake_model_does_not_touch_any_boto_client(traced):
    llm = FakeLlm("x")

    assert traced.tracer.wrap_llm(llm).inner is llm  # nothing else changed on it


# ------------------------------------------------------------------ shutdown and isolation
def test_shutdown_flushes_and_stops_the_client(traced, monkeypatch):
    calls = []
    # A context: the patch is undone before the fixture shuts the client down for real (the autouse fixture
    # of conftest.py uses monkeypatch too, so a plain patch would still be active during that teardown).
    with monkeypatch.context() as patched:
        patched.setattr(traced.client, "shutdown", lambda: calls.append("shutdown"))
        traced.tracer.shutdown()

    assert calls == ["shutdown"]


def test_a_failing_shutdown_is_swallowed_with_one_warning(traced, monkeypatch, caplog):
    def broken():
        raise RuntimeError(f"cannot shut down {SECRET_KEY}")

    caplog.set_level(logging.INFO)
    with monkeypatch.context() as patched:
        patched.setattr(traced.client, "shutdown", broken)
        traced.tracer.shutdown()

    text = " ".join(r.getMessage() for r in caplog.records)
    assert "RuntimeError" in text and SECRET_KEY not in text


def test_two_clients_do_not_share_spans_or_the_global_provider():
    before = otel_trace.get_tracer_provider()
    first, second = make_traced(), make_traced()
    try:
        assert first.public_key != second.public_key
        with first.tracer.job_run(sentinel_job()):
            pass
        with second.tracer.job_run(job([case(1, 1)], disruption_id=9)):
            pass

        assert [s.name for s in first.spans()] == ["disruption-job"]
        assert [s.name for s in second.spans()] == ["disruption-job"]
        assert attr(first.spans()[0], "session.id") == "disruption-3"
        assert attr(second.spans()[0], "session.id") == "disruption-9"
        assert otel_trace.get_tracer_provider() is before
    finally:
        first.client.shutdown()
        second.client.shutdown()


def test_a_shut_down_client_is_never_given_to_the_next_test():
    first = make_traced()
    first.client.shutdown()

    second = make_traced()
    try:
        assert second.client is not first.client
        with second.tracer.job_run(sentinel_job()):
            pass
        assert len(second.spans()) == 1
    finally:
        second.client.shutdown()


def test_the_client_type_is_the_real_langfuse_client(traced):
    assert isinstance(traced.client, Langfuse)


# ---------------------------------------------------------------- the explanation nodes (PR 7.8)
from app.explain import Draft  # noqa: E402
from app.explain_guardrail import RULES  # noqa: E402
from app.law import Passage, Situation  # noqa: E402

S_OUT, S_RET = Situation("outbound", True, True), Situation("return", True, False)
EXPLAIN_NODES = {
    "plan_explanations": ({"cases", "situations"}, {"with_passages", "rag"}),
    "explain": ({"pending", "attempt"}, {"drafted", "llm_errors"}),
    "guardrail": ({"drafts"}, {"accepted", "rejected", "reasons"}),
    "finalize_explanations": ({"pending"}, {"model", "template"}),
}


def explain_state(**changes):
    state = {
        "open_cases": [object(), object(), object()],
        "situations": [S_OUT, S_RET],
        "passages": {S_OUT: [Passage("6(c)", "SECRET-PASSAGE")], S_RET: [Passage("12", "SECRET-PASSAGE")]},
        "rag_source": "ragflow",
        "texts": {S_OUT: "SECRET-FINAL-TEXT"},
        "pending": [S_RET],
        "drafts": {S_RET: Draft("SECRET-DRAFT")},
        "attempt": 1, "calls": 2, "llm_errors": 0, "accepted": 1, "rejected": 1, "reasons": {"digit": 1},
    }
    return {**state, **changes}


@pytest.mark.parametrize("name", sorted(EXPLAIN_NODES))
def test_the_explanation_summaries_have_exactly_their_allow_listed_keys(name):
    wanted_in, wanted_out = EXPLAIN_NODES[name]
    state = explain_state()

    assert set(tracing.summarize_node_output(name, state)) == wanted_out
    if name != "plan_explanations":  # its input needs the held offers: see test_tracing_graph.py
        assert set(tracing.summarize_node_input(name, state)) == wanted_in


def test_the_explanation_summaries_hold_the_planned_numbers():
    state = explain_state()

    assert tracing.summarize_node_output("plan_explanations", state) == {"with_passages": 2, "rag": "ragflow"}
    assert tracing.summarize_node_input("explain", state) == {"pending": 1, "attempt": 2}  # the attempt now running
    assert tracing.summarize_node_output("explain", state) == {"drafted": 1, "llm_errors": 0}
    assert tracing.summarize_node_input("guardrail", state) == {"drafts": 1}
    assert tracing.summarize_node_output("guardrail", state) == {"accepted": 1, "rejected": 1, "reasons": {"digit": 1}}
    assert tracing.summarize_node_input("finalize_explanations", state) == {"pending": 1}
    assert tracing.summarize_node_output("finalize_explanations", state) == {"model": 1, "template": 1}


@pytest.mark.parametrize("name", sorted(EXPLAIN_NODES))
def test_a_summary_does_not_raise_when_keys_are_missing(name):
    # A node that failed early leaves keys out. A summary must never raise (tracing never breaks a job).
    wanted_in, wanted_out = EXPLAIN_NODES[name]

    assert set(tracing.summarize_node_input(name, {})) == wanted_in
    assert set(tracing.summarize_node_output(name, {})) == wanted_out
    assert set(tracing.summarize_node_input(name, {"open_cases": None, "held": None})) == wanted_in


def test_missing_keys_give_zero_and_none():
    assert tracing.summarize_node_input("plan_explanations", {}) == {"cases": 0, "situations": 0}
    assert tracing.summarize_node_output("plan_explanations", {}) == {"with_passages": 0, "rag": "none"}
    assert tracing.summarize_node_output("explain", {}) == {"drafted": 0, "llm_errors": 0}
    assert tracing.summarize_node_output("guardrail", {}) == {"accepted": 0, "rejected": 0, "reasons": {}}
    assert tracing.summarize_node_output("finalize_explanations", {}) == {"model": 0, "template": 0}


def test_rag_is_one_of_four_fixed_words_and_reasons_are_the_guardrail_codes_only():
    for word in ("ragflow", "file", "none", "error"):
        assert tracing.summarize_node_output("plan_explanations", {"rag_source": word})["rag"] == word
    assert tracing.summarize_node_output("plan_explanations", {"rag_source": "http://rag.example/key"})["rag"] == "none"

    reasons = {"digit": 2, "markup": 1, "a secret sentence": 5, "<script>": 1}
    out = tracing.summarize_node_output("guardrail", {"reasons": reasons})["reasons"]
    assert out == {"digit": 2, "markup": 1}
    assert {code for code, _ in RULES} >= set(out)


def test_no_summary_has_a_text_a_passage_or_a_draft():
    state = explain_state()

    for name in EXPLAIN_NODES:
        text = repr((tracing.summarize_node_input(name, state), tracing.summarize_node_output(name, state)))
        assert "SECRET" not in text
