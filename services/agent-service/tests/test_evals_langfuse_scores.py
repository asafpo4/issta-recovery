"""Sending the eval scores to Langfuse (18.4). The traces are made by the REAL Langfuse client on an in-memory
exporter (nothing leaves the process); the scores are recorded by a subclass that never sends them."""

import inspect
import json
import uuid

import pytest
from langfuse import Langfuse
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.evals import langfuse_scores
from app.evals.langfuse_scores import (
    INFINITY_CAP,
    MODES,
    SCORE_NAMES,
    environment_of,
    safe_output,
    safe_scores,
    score_value,
    send_results,
)
from app.evals.runner import ScenarioResult, run_all
from tests.tracing_helpers import SECRET_KEY, attr, input_of, output_of

RUN = "20261209-120000"


class RecordingLangfuse(Langfuse):
    """The real client for traces; create_score records the call and sends nothing."""

    recorded: list

    def create_score(self, **kwargs):
        self.recorded.append(kwargs)


@pytest.fixture
def client():
    exporter = InMemorySpanExporter()
    value = RecordingLangfuse(
        public_key=f"pk-lf-test-{uuid.uuid4().hex}", secret_key=SECRET_KEY, base_url="http://127.0.0.1:9",
        environment="eval-offline", tracer_provider=TracerProvider(), span_exporter=exporter,
    )
    value.recorded = []
    value.exporter = exporter
    yield value
    value.shutdown()


def roots(client):
    client.flush()
    return [s for s in client.exporter.get_finished_spans() if s.name.startswith("eval-")]


def result(name="A2", question="Q1", scores=None, details=None, failures=(), warnings=()):
    return ScenarioResult(name, question, scores or {}, details or {}, list(failures), list(warnings))


# ---------------------------------------------------------------- score_value: None, infinity, booleans
def test_none_and_nan_are_skipped():
    assert score_value(None) is None
    assert score_value(float("nan")) is None


def test_booleans_and_zero_one_are_sent_as_numbers():
    assert score_value(True) == 1.0 and score_value(False) == 0.0
    assert score_value(1) == 1.0 and score_value(0) == 0.0
    assert all(type(score_value(v)) is float for v in (True, 0, 1, 0.5))


def test_infinity_is_capped_at_the_cap_with_its_sign():
    # Langfuse cannot store infinity. A cost ratio of "infinite" (the fallback costs nothing, the choice does) is
    # sent as the cap, which is far above any threshold of "at most 1", so it still fails.
    assert INFINITY_CAP == 10.0
    assert score_value(float("inf")) == 10.0 and score_value(float("-inf")) == -10.0


def test_an_ordinary_number_is_sent_as_it_is():
    assert score_value(0.5) == 0.5 and score_value(7.0) == 7.0 and score_value(3) == 3.0


def test_a_value_that_is_not_a_number_is_skipped_never_sent_as_text():
    assert score_value("SECRET") is None and score_value([1]) is None


# ---------------------------------------------------------------- safe_scores: the allow-list of names
def test_only_allow_listed_score_names_are_kept_in_a_fixed_order_and_none_is_dropped():
    scores = safe_scores(result(scores={
        "stable": 1, "valid": True, "cost_vs_fallback": None, "coverage_vs_optimal": float("inf"),
        "prompt": "SECRET-PROMPT", "secret_score": 5,
    }))
    assert scores == {"valid": 1.0, "coverage_vs_optimal": 10.0, "stable": 1.0}
    assert list(scores) == [n for n in SCORE_NAMES if n in scores]


def test_the_allow_listed_names_are_the_scores_of_the_plan():
    assert set(SCORE_NAMES) == {
        "valid", "violations", "coverage_vs_fallback", "coverage_vs_optimal", "priority_inversions",
        "priority_inversions_unexcused", "first_before_second", "cost_vs_fallback", "stable",
        "final_correct", "from_model", "retrieval_complete", "template_correct",
    }


# ---------------------------------------------------------------- safe_output: fixed words and counts only
def test_the_output_keeps_only_fixed_words_and_counts():
    q1 = safe_output(result(details={"source": "fallback", "reason": "worse_coverage", "attempts": 2,
                                     "options": {1: ["F1"]}}))
    assert q1 == {"source": "fallback", "reason": "worse_coverage", "attempts": 2}
    q2 = safe_output(result("E1", "Q2", details={"from_model": 1, "first_try": False, "first_code": "digit",
                                                 "problems": ["forbidden_phrase:may be entitled"]}))
    assert q2 == {"from_model": 1, "first_try": 0, "first_code": "digit", "problems": 1}


def test_a_word_that_is_not_in_the_fixed_vocabulary_is_dropped():
    out = safe_output(result(details={"source": "SECRET-SOURCE", "reason": "SECRET-REASON", "attempts": "SECRET"}))
    assert out == {}
    out = safe_output(result("E1", "Q2", details={"first_code": "SECRET-CODE", "from_model": "SECRET"}))
    assert out == {}


def test_a_model_error_code_of_the_explanation_is_a_fixed_word_too():
    out = safe_output(result("E1", "Q2", details={"first_code": "llm_error:timeout"}))
    assert out == {"first_code": "llm_error:timeout"}


# ---------------------------------------------------------------- the traces and scores
def test_one_trace_per_scenario_with_the_mode_the_tags_and_only_the_four_metadata_fields(client):
    summary = send_results(client, [result("A2", scores={"valid": 1})], "offline", repeat=3, run_id=RUN)
    (root,) = roots(client)
    assert (summary.traces, summary.scores, summary.errors) == (1, 1, [])
    assert attr(root, "langfuse.trace.name") == "eval-offline"
    assert list(attr(root, "langfuse.trace.tags")) == ["eval", "offline"]
    assert attr(root, "langfuse.environment") == "eval-offline"
    assert attr(root, "session.id") == f"eval-offline-{RUN}"
    metadata = {k.removeprefix("langfuse.trace.metadata."): json.loads(v) for k, v in root.attributes.items()
                if k.startswith("langfuse.trace.metadata.")}  # the SDK stores each value as JSON text
    assert metadata == {"scenario": "A2", "question": "Q1", "mode": "offline", "repeat": "3"}
    assert input_of(root) == {"scenario": "A2", "question": "Q1", "mode": "offline", "repeat": 3}


def test_the_real_mode_is_marked_everywhere_so_it_cannot_be_taken_for_offline():
    assert MODES == ("offline", "real")
    assert environment_of("offline") == "eval-offline" and environment_of("real") == "eval-real"


def test_the_scores_of_a_real_mode_run_go_to_the_real_environment_too(client):
    send_results(client, [result("A2", scores={"valid": 1})], "real", run_id=RUN)
    assert [c["environment"] for c in client.recorded] == ["eval-real"]


def test_a_real_mode_run_has_the_real_tag_name_and_session(client):
    send_results(client, [result("A2", scores={"valid": 1})], "real", run_id=RUN)
    (root,) = roots(client)
    assert attr(root, "langfuse.trace.name") == "eval-real"
    assert list(attr(root, "langfuse.trace.tags")) == ["eval", "real"]
    assert attr(root, "session.id") == f"eval-real-{RUN}"
    assert attr(root, "langfuse.environment") == "eval-real"  # even though this client was made for offline
    assert "offline" not in json.dumps({k: str(v) for k, v in root.attributes.items()})


def test_an_unknown_mode_is_refused(client):
    with pytest.raises(ValueError):
        send_results(client, [result()], "fake", run_id=RUN)
    with pytest.raises(ValueError):
        environment_of("fake")


def test_every_score_goes_to_the_trace_of_its_scenario_as_a_number(client):
    send_results(client, [result("A2", scores={"valid": 1, "stable": 1}),
                          result("E1", "Q2", scores={"final_correct": 1})], "offline", run_id=RUN)
    spans = {attr(s, "langfuse.trace.metadata.scenario"): s for s in roots(client)}
    trace_of = {name: format(span.context.trace_id, "032x") for name, span in spans.items()}
    assert client.recorded == [
        {"trace_id": trace_of["A2"], "name": "valid", "value": 1.0, "data_type": "NUMERIC",
         "environment": "eval-offline"},
        {"trace_id": trace_of["A2"], "name": "stable", "value": 1.0, "data_type": "NUMERIC",
         "environment": "eval-offline"},
        {"trace_id": trace_of["E1"], "name": "final_correct", "value": 1.0, "data_type": "NUMERIC",
         "environment": "eval-offline"},
    ]


def test_the_offline_scenarios_make_one_trace_each_and_the_expected_scores(client):
    results = run_all()
    summary = send_results(client, results, "offline", run_id=RUN)
    # By hand: 23 scenarios, so 23 traces. A Q2 scenario sends 4 scores (final_correct, from_model,
    # retrieval_complete, template_correct). A Q1 scenario sends up to 9 and none of its 9 is None in these 12
    # scenarios (cost_vs_fallback is None only when the allocation serves another number of people than allocate()).
    # 12 Q1 x 9 + 11 Q2 x 4 = 108 + 44 = 152.
    assert (summary.traces, summary.errors) == (23, [])
    assert summary.scores == len(client.recorded) == 152
    names = [attr(s, "langfuse.trace.metadata.scenario") for s in roots(client)]
    assert names == ["A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8", "A9", "A10", "A11", "A12",
                     "E1", "E2", "E3", "E4", "E5", "E6", "E7", "E8", "E9", "E10", "E11"]
    e1_root = roots(client)[names.index("E1")]
    e1 = {c["name"]: c["value"] for c in client.recorded if c["trace_id"] == format(e1_root.context.trace_id, "032x")}
    assert e1 == {"final_correct": 1.0, "from_model": 1.0, "retrieval_complete": 1.0, "template_correct": 1.0}
    # no comment and no metadata on a score: only the trace, the name, the number, its type and the environment
    assert all(set(c) == {"trace_id", "name", "value", "data_type", "environment"} for c in client.recorded)


def test_the_trace_output_is_the_allow_listed_output(client):
    send_results(client, [result("A3", details={"source": "fallback", "reason": "worse_coverage", "attempts": 2})],
                 "offline", run_id=RUN)
    assert output_of(roots(client)[0]) == {"source": "fallback", "reason": "worse_coverage", "attempts": 2}


# ---------------------------------------------------------------- privacy: the allow-list holds by construction
SECRETS = ("SECRET-PROMPT", "SECRET-REASON", "SECRET-FLIGHT", "SECRET-ANSWER", "SECRET-CODE", "SECRET-FAILURE",
           "SECRET-WARNING", "SECRET-SCORE")


def everything_sent(client) -> str:
    spans = client.exporter.get_finished_spans()
    attributes = [{k: str(v) for k, v in s.attributes.items()} for s in spans]
    return json.dumps([attributes, client.recorded], default=str)


def test_nothing_outside_the_allow_list_is_sent_whatever_the_result_holds(client):
    dirty = result(
        scores={"valid": 1, "prompt": "SECRET-PROMPT", "SECRET-SCORE": 5},
        details={"source": "model", "reason": "SECRET-REASON", "attempts": 1, "options": {1: ["SECRET-FLIGHT"]},
                 "model_answer": "SECRET-ANSWER", "first_code": "SECRET-CODE"},
        failures=["SECRET-FAILURE"], warnings=["SECRET-WARNING"],
    )
    send_results(client, [dirty], "offline", run_id=RUN)
    roots(client)
    sent = everything_sent(client)
    for secret in SECRETS:
        assert secret not in sent, secret


def test_a_real_run_sends_no_model_text_no_prompt_and_no_failure_text(client):
    send_results(client, run_all(), "offline", run_id=RUN)
    roots(client)
    sent = everything_sent(client)
    for text in ("replacement flight", "You may choose", "entitled", "<data>", "passenger", "flight_number",
                 "9002", "traveler", "@", "http", "pk-lf", SECRET_KEY):
        assert text not in sent, text


def test_a_scenario_name_that_is_not_one_of_ours_is_not_sent_and_is_reported(client):
    summary = send_results(client, [result("alice@example.com", scores={"valid": 1}),
                                    result("A2", scores={"valid": 1})], "offline", run_id=RUN)
    assert (summary.traces, summary.scores, summary.errors) == (1, 1, ["ValueError"])
    assert "alice" not in everything_sent(client)


def test_a_question_that_is_not_q1_or_q2_is_not_sent(client):
    summary = send_results(client, [result("A2", question="SECRET-QUESTION", scores={"valid": 1})],
                           "offline", run_id=RUN)
    assert (summary.traces, summary.errors) == (0, ["ValueError"])
    assert "SECRET-QUESTION" not in everything_sent(client)


# ---------------------------------------------------------------- one failing send does not stop the others
def test_a_failure_while_sending_one_trace_is_counted_by_class_name_and_the_rest_go_on(client, monkeypatch):
    real = client.start_as_current_observation
    calls = {"n": 0}

    def flaky(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("SECRET-FAILURE with a url http://x")
        return real(**kwargs)

    monkeypatch.setattr(client, "start_as_current_observation", flaky)
    summary = send_results(client, [result("A2", scores={"valid": 1}), result("A3", scores={"valid": 1})],
                           "offline", run_id=RUN)
    assert (summary.traces, summary.scores, summary.errors) == (1, 1, ["RuntimeError"])  # the class name only


# ---------------------------------------------------------------- the real SDK API
def test_the_calls_used_exist_in_the_installed_sdk():
    score = inspect.signature(Langfuse.create_score).parameters
    assert {"trace_id", "name", "value", "data_type"} <= set(score)
    observation = inspect.signature(Langfuse.start_as_current_observation).parameters
    assert {"name", "as_type", "input"} <= set(observation)
    assert hasattr(langfuse_scores, "propagate_attributes")
