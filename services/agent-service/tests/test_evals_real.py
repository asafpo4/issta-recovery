"""The real-model run of the evals (18.8b): `python -m app.evals --real`.

EVERY test uses a fake client. Nothing here builds the real client, calls AWS or opens a network connection: a test
makes the real constructors fail if they are called.
"""

import json
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import app.llm
from app.config import Settings, get_settings
from app.evals import real_run, runner
from app.evals.real_run import (
    CapReached,
    CountingLlm,
    REAL_NAMES,
    aggregate_q1,
    aggregate_q2,
    build_plan,
    main_real,
    parse_args,
    plan_lines,
    real_failures,
)
from app.evals.runner import ScenarioResult, _with_markers, answer_json, LAW_FILE
from app.evals.scenarios import scenario_by_name
from app.evals.scoring_explanation import ExplanationRun
from app.job_graph import MAX_PASSAGES, search_query
from app.law import Situation
from app.llm import FakeLlm
from app.rag import FileRetriever
from tests.test_evals_langfuse_scores import RecordingLangfuse
from tests.tracing_helpers import SECRET_KEY, attr

SENTINEL = "zzzsentinelzzz"  # a word of a "model answer" that must never be printed or sent
MODEL_ID = "test-model-id-from-settings"


# ------------------------------------------------------------------------------------------------ helpers
def fake_settings(mode: str = "bedrock") -> Settings:
    return Settings(
        _env_file=None, app_env="aws", suppliers_url="http://10.0.0.1:8001", trips_url="http://10.0.0.1:8000",
        internal_key="test-internal-key-0123456789", llm_mode=mode, bedrock_model_id=MODEL_ID,
        sqs_endpoint_url=None, jobs_queue_name="q", aws_region="us-east-1",
    )


class Garbage:
    """A model that always answers with text nobody can use: every Q1 falls back, every Q2 gets the template."""

    def __init__(self):
        self.prompts = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return "no"


class Factory:
    """The llm_factory of main_real: remembers how it was asked, and gives the fake model."""

    def __init__(self, llm):
        self.llm, self.asked = llm, []

    def __call__(self, settings):
        self.asked.append(settings)
        return self.llm


def boom_factory(settings):
    raise AssertionError("a client was built")


def ask_yes(prompt: str) -> str:
    return "yes"


def terminal() -> bool:
    return True


def go(argv, llm=None, *, names=None, ask=ask_yes, is_terminal=terminal, settings=None):
    """main_real with the fake model. Returns (exit code, factory)."""
    factory = Factory(llm if llm is not None else Garbage())
    code = main_real(argv, llm_factory=factory, ask=ask, is_terminal=is_terminal,
                     settings=settings or fake_settings(), names=names)
    return code, factory


def explanation_text(name: str) -> str:
    """The scripted text of an explanation scenario with its markers, as the real model would write them."""
    scenario = scenario_by_name(name)
    situation = Situation(*scenario.situation)
    passages = FileRetriever(LAW_FILE).search(search_query(situation), MAX_PASSAGES)
    return _with_markers(scenario.model_texts[-1], passages)


# ------------------------------------------------------------------------------------------------ no real client
@pytest.fixture(autouse=True)
def the_real_client_can_never_be_built(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the real model client was constructed in a test")

    monkeypatch.setattr(app.llm, "get_llm_client", refuse)
    monkeypatch.setattr(real_run, "get_llm_client", refuse)
    monkeypatch.setattr(app.llm.BedrockLlm, "__init__", refuse)
    monkeypatch.setattr(app.llm, "_bedrock_runtime", refuse)
    import boto3

    monkeypatch.setattr(boto3, "Session", refuse)
    for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"):
        monkeypatch.setenv(name, "")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_the_fake_client_is_the_only_client_constructed(capsys):
    llm = Garbage()
    code, factory = go(["--real", "--runs", "1"], llm)
    assert code == 0
    assert len(factory.asked) == 1  # the factory, once: it is where the real client would be made
    assert llm.prompts  # and it is the fake that answered


def test_the_model_id_is_read_from_the_settings_and_never_typed_in_the_code():
    source = Path(real_run.__file__).read_text().lower()
    assert "amazon.nova" not in source and "us.amazon" not in source
    assert "bedrock_model_id" in source


def test_the_plan_shows_the_model_id_of_the_settings(capsys):
    go(["--real"], names=("A1",))
    assert MODEL_ID in capsys.readouterr().out


# ------------------------------------------------------------------------------------------------ the scenarios
def test_the_real_scenarios_are_the_seventeen_of_the_plan():
    assert REAL_NAMES == ("A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8", "A11",
                          "E1", "E2", "E3", "E4", "E5", "E6", "E7", "E8")
    assert len(REAL_NAMES) == 17 and sum(n.startswith("A") for n in REAL_NAMES) == 9


def test_every_scenario_is_either_real_or_left_out_with_a_reason():
    left = set(real_run.LEFT_OUT)
    assert left == {"A9", "A10", "A12", "E9", "E10", "E11"}
    assert left.isdisjoint(REAL_NAMES)
    assert all(reason.strip() for reason in real_run.LEFT_OUT.values())
    assert {s.name for s in runner.SCENARIOS} == left | set(REAL_NAMES)


# ------------------------------------------------------------------------------------------------ the arguments
def test_the_default_is_4_runs_and_a_cap_of_150():
    options = parse_args(["--real"])
    assert (options.runs, options.max_calls, options.langfuse) == (4, 150, False)


def test_the_arguments_are_read():
    options = parse_args(["--real", "--langfuse", "--runs", "2", "--max-calls", "30"])
    assert (options.runs, options.max_calls, options.langfuse) == (2, 30, True)


@pytest.mark.parametrize("argv", [
    ["--real", "--runs"], ["--real", "--runs", "0"], ["--real", "--runs", "x"], ["--real", "--runs", "-1"],
    ["--real", "--runs", "99"], ["--real", "--max-calls", "0"], ["--real", "--max-calls", "abc"],
    ["--real", "--max-calls", "100000"], ["--real", "--bogus"], ["--real", "--runs", "2", "--runs", "3"],
    ["--runs", "3"], ["--max-calls", "10"],
])
def test_a_wrong_command_line_is_refused_with_exit_2_and_nothing_is_called(argv, capsys):
    assert main_real(argv, llm_factory=boom_factory, ask=ask_yes, is_terminal=terminal,
                     settings=fake_settings()) == 2
    captured = capsys.readouterr()
    assert "usage" in captured.err.lower() and captured.out == ""


# ------------------------------------------------------------------------------------------------ the plan
def test_the_plan_numbers_for_the_default_run():
    plan = build_plan(REAL_NAMES, runs=4, cap=150, model_id=MODEL_ID)
    assert plan.calls_per_run == 34  # 17 scenarios x 2 calls (an answer and one retry)
    assert plan.max_calls == 136 and plan.cap == 150
    assert plan.max_cost > Decimal(0)
    lines = "\n".join(plan_lines(plan))
    for text in ("Scenarios (17)", "Left out (6)", "Runs per scenario: 4", "Maximum model calls: 136",
                 "Hard cap: 150", "Estimated maximum cost", MODEL_ID):
        assert text in lines
    assert "NOT CONFIRMED" in lines  # the price was not confirmed from the pricing page
    assert "stop" not in lines.lower().replace("stopped", "")  # the cap is above the maximum: no warning


def test_the_plan_numbers_follow_the_runs_and_the_scenarios():
    assert build_plan(REAL_NAMES, runs=2, cap=150, model_id=MODEL_ID).max_calls == 68
    assert build_plan(("A1", "E1"), runs=3, cap=150, model_id=MODEL_ID).max_calls == 12  # 2 x 2 x 3
    small = build_plan(("A1",), runs=1, cap=150, model_id=MODEL_ID)
    big = build_plan(REAL_NAMES, runs=4, cap=150, model_id=MODEL_ID)
    assert big.max_cost > small.max_cost  # the cost follows the calls


def test_a_cap_below_the_maximum_is_said_in_the_plan():
    lines = "\n".join(plan_lines(build_plan(REAL_NAMES, runs=4, cap=10, model_id=MODEL_ID)))
    assert "Hard cap: 10" in lines and "stop" in lines.lower() and "136" in lines


def test_the_plan_is_printed_before_anything_is_asked_or_called(capsys):
    seen = []

    def ask(prompt):
        seen.append(capsys.readouterr().out)
        return "yes"

    go(["--real", "--runs", "1"], ask=ask)
    assert "Maximum model calls: 34" in seen[0] and "Hard cap: 150" in seen[0]


# ------------------------------------------------------------------------------------------------ the question
def test_without_a_terminal_nothing_is_called_and_the_exit_is_2(capsys):
    code = main_real(["--real"], llm_factory=boom_factory, ask=lambda p: pytest.fail("asked"),
                     is_terminal=lambda: False, settings=fake_settings())
    out = capsys.readouterr().out
    assert code == 2 and "nothing was called" in out.lower()
    assert "Maximum model calls: 136" in out  # the plan is still shown


@pytest.mark.parametrize("answer", ["no", "", "y", "Yes please", "YES", "yes!"])
def test_any_answer_but_yes_means_no_call_and_exit_2(answer, capsys):
    code = main_real(["--real"], llm_factory=boom_factory, ask=lambda p: answer, is_terminal=terminal,
                     settings=fake_settings())
    assert code == 2 and "nothing was called" in capsys.readouterr().out.lower()


def test_an_end_of_input_means_no(capsys):
    def ask(prompt):
        raise EOFError

    assert main_real(["--real"], llm_factory=boom_factory, ask=ask, is_terminal=terminal,
                     settings=fake_settings()) == 2


def test_yes_is_accepted_with_spaces_around_it(capsys):
    code, _ = go(["--real", "--runs", "1"], ask=lambda p: "  yes \n")
    assert code == 0


# ------------------------------------------------------------------------------------------------ settings
def test_the_fake_mode_of_the_settings_is_refused_with_one_line_and_exit_2(capsys):
    code = main_real(["--real"], llm_factory=boom_factory, ask=ask_yes, is_terminal=terminal,
                     settings=fake_settings("fake"))
    captured = capsys.readouterr()
    lines = [line for line in captured.err.splitlines() if line.strip()]
    assert code == 2 and len(lines) == 1 and "LLM_MODE" in lines[0] and captured.out == ""


def test_a_factory_that_fails_gives_the_class_name_only(capsys):
    def broken(settings):
        raise RuntimeError("SECRET-DETAIL arn:aws:iam::123456789012:role/x")

    code = main_real(["--real", "--runs", "1"], llm_factory=broken, ask=ask_yes, is_terminal=terminal,
                     settings=fake_settings())
    captured = capsys.readouterr()
    assert code == 2 and "RuntimeError" in captured.err
    assert "SECRET-DETAIL" not in captured.out + captured.err and "123456789012" not in captured.out + captured.err


# ------------------------------------------------------------------------------------------------ the cap
def test_the_counting_wrapper_passes_calls_through_and_stops_exactly_at_the_cap():
    inner = FakeLlm("ok")
    counter = CountingLlm(inner, cap=3)
    assert [counter.complete("a"), counter.complete("b"), counter.complete("c")] == ["ok"] * 3
    assert counter.calls == 3 and not counter.hit_cap
    with pytest.raises(CapReached):
        counter.complete("d")
    assert counter.calls == 3 and counter.hit_cap and len(inner.prompts) == 3  # the 4th never reached the model


def test_a_retry_inside_the_real_client_counts_as_a_call_too():
    """The real BedrockLlm may ask twice for one complete() (a timeout, one retry). The cap counts requests."""

    class Boto:
        def __init__(self):
            self.requests = 0

        def converse(self, **kwargs):
            self.requests += 1
            return "answer"

    class LooksLikeBedrock:
        def __init__(self):
            self.client = Boto()

        def complete(self, prompt):
            self.client.converse(modelId="x")  # the first try
            return self.client.converse(modelId="x")  # the retry

    inner = LooksLikeBedrock()
    boto = inner.client
    counter = CountingLlm(inner, cap=3)
    assert counter.complete("a") == "answer" and counter.calls == 2
    with pytest.raises(CapReached):  # the second complete: its first request is the third, its retry is the fourth
        counter.complete("b")
    assert counter.calls == 3 and counter.hit_cap and boto.requests == 3  # the fourth never reached the model


def test_the_counting_wrapper_counts_a_call_that_fails():
    from app.llm import LlmError

    counter = CountingLlm(FakeLlm(LlmError("timeout")), cap=5)
    with pytest.raises(LlmError):
        counter.complete("x")
    assert counter.calls == 1


def test_the_run_stops_exactly_at_the_cap_and_the_report_says_so(capsys):
    llm = Garbage()
    code, _ = go(["--real", "--max-calls", "5"], llm)
    out = capsys.readouterr().out
    assert len(llm.prompts) == 5  # exactly the cap, never more
    assert code == 0
    assert "STOPPED AT THE CAP" in out and "Model calls made: 5 of 5" in out
    # A1 and A2 used 2 calls each. A3 got the 5th call, then the cap: its result is dropped, not half counted.
    # 17 scenarios x 4 runs = 68 runs, 2 finished, so 66 were not run.
    assert "Not run: 66 of 68" in out
    assert "A3 run 1" in out  # the first one that was not run


def test_a_run_that_stays_under_the_cap_says_nothing_about_it(capsys):
    code, _ = go(["--real", "--runs", "1", "--max-calls", "150"])
    out = capsys.readouterr().out
    assert code == 0 and "STOPPED AT THE CAP" not in out and "Model calls made: 34 of 150" in out


# ------------------------------------------------------------------------------------------------ the report
def test_the_report_has_a_line_per_scenario_and_the_totals(capsys):
    code, _ = go(["--real", "--runs", "2"])
    out = capsys.readouterr().out
    assert code == 0
    rows = {line.split()[0]: line for line in out.splitlines() if line.split() and line.split()[0] in REAL_NAMES}
    assert list(rows) == list(REAL_NAMES)
    # Garbage answers: no answer accepted, every Q1 fell back (parse_error), every explanation is the template.
    assert "runs=2 accepted=0 fallback=2 parse_error=2" in rows["A1"]
    assert "guard_first_pass=0.00" in rows["E1"] and "model_used_rate=0.00" in rows["E1"]
    assert "final_correct_rate=1.00" in rows["E1"]
    assert "model_correct=n/a" in rows["E1"]  # no model text at all: nothing to divide
    assert "Total Q1" in out and "Total Q2" in out


def test_a_real_run_has_no_pass_or_fail_against_the_scripted_expectations(capsys):
    go(["--real", "--runs", "1"])
    out = capsys.readouterr().out
    rows = [line.split() for line in out.splitlines() if line.split() and line.split()[0] in REAL_NAMES]
    assert rows and all("PASS" not in row and "FAIL" not in row for row in rows)  # no result column
    assert "expected source" not in out and "expected attempts" not in out and "FAIL:" not in out


def test_the_report_holds_no_prompt_no_model_text_and_no_key(capsys):
    llm = FakeLlm(f"{SENTINEL} {SENTINEL}")
    code, _ = go(["--real", "--runs", "1"], llm)
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert llm.prompts  # the fake was really asked
    assert SENTINEL not in text
    assert "candidates" not in text and "[P1]" not in text  # nothing of a prompt
    assert "arn:aws" not in text


# ------------------------------------------------------------------------------------------------ hard failures
def test_a_hard_threshold_failing_in_a_run_gives_exit_1_and_names_the_scenario_and_run(capsys):
    good = explanation_text("E1")
    # A text that the guardrail accepts (it cites every required section) but that denies the compensation: final_correct fails.
    scenario = scenario_by_name("E1")
    passages = FileRetriever(LAW_FILE).search(search_query(Situation(*scenario.situation)), MAX_PASSAGES)
    weak = _with_markers("You may choose a refund or a replacement flight, as you prefer {6(a)(2)}. "
                         "You are not entitled to compensation, whatever the notice was {6(a)(3)}.", passages)
    code, _ = go(["--real", "--runs", "2"], FakeLlm([good, weak]), names=("E1",))
    out = capsys.readouterr().out
    assert code == 1
    assert "FAIL: E1 run 2: final_correct=0" in out
    assert "E1 run 1" not in "".join(line for line in out.splitlines() if line.startswith("FAIL"))
    assert "forbidden_phrase:you are not entitled" in out  # the code of the problem, our own table, no text of the model


def test_a_good_run_of_the_same_scenario_exits_0(capsys):
    good = explanation_text("E1")
    code, _ = go(["--real", "--runs", "2"], FakeLlm([good, good]), names=("E1",))
    assert code == 0


def test_the_hard_thresholds_are_the_rules_and_the_unexcused_inversions_are_only_reported():
    ok_q1 = {"valid": 1, "first_before_second": 0, "stable": 1, "priority_inversions_unexcused": 3}
    assert real_failures("Q1", ok_q1) == []  # reported, not hard: a real model may pass the guardrail and invert
    assert real_failures("Q1", {**ok_q1, "valid": 0}) == ["valid=0"]
    assert real_failures("Q1", {**ok_q1, "first_before_second": 1}) == ["first_before_second=1"]
    assert real_failures("Q1", {**ok_q1, "stable": 0}) == ["stable=0"]
    assert real_failures("Q2", {"final_correct": 1, "template_correct": 1}) == []
    assert real_failures("Q2", {"final_correct": 0, "template_correct": 1}) == ["final_correct=0"]
    assert real_failures("Q2", {"final_correct": 1, "template_correct": 0}) == ["template_correct=0"]


# ------------------------------------------------------------------------------------------------ the aggregates
def q1(source, reason, coverage, cost, inversions_unexcused=0):
    scores = {"coverage_vs_fallback": coverage, "cost_vs_fallback": cost,
              "priority_inversions_unexcused": inversions_unexcused}
    return ScenarioResult("A3", "Q1", scores, {"source": source, "reason": reason, "attempts": 1})


def test_the_q1_aggregates_on_a_small_scripted_set():
    results = [
        q1("model", None, 1.0, None),
        q1("model", None, 1.0, 0.5),
        q1("fallback", "worse_coverage", 0.5, 1.0, inversions_unexcused=2),
        q1("fallback", "llm_error:timeout", 1.0, 2.0),
    ]
    summary = aggregate_q1(results)
    assert summary.runs == 4 and summary.accepted == 2 and summary.fallback == 2
    assert summary.reasons == {"worse_coverage": 1, "llm_error:timeout": 1}
    assert summary.coverage == pytest.approx((1.0 + 1.0 + 0.5 + 1.0) / 4)  # 0.875
    assert summary.cost == pytest.approx((0.5 + 1.0 + 2.0) / 3)  # the None is left out: 1.1666...
    assert summary.cheaper == 1  # only the 0.5 is STRICTLY below 1
    assert summary.unexcused_runs == 1


def test_the_q1_aggregates_of_nothing_are_not_a_division_by_zero():
    summary = aggregate_q1([])
    assert (summary.runs, summary.accepted, summary.fallback) == (0, 0, 0)
    assert summary.coverage is None and summary.cost is None and summary.cheaper == 0


def test_the_q2_aggregates_on_a_small_scripted_set():
    situation = Situation("outbound", True, True)
    passages = FileRetriever(LAW_FILE).search(search_query(situation), MAX_PASSAGES)
    right = ("You may choose a refund or a replacement flight (section 6(a)(2)). "
             "You are entitled to the compensation listed above (section 6(a)(3), Schedule 1).")
    weak = ("You may choose a refund or a replacement flight (section 6(a)(2)). "
            "No compensation is owed when you were told long enough (section 6(c)).")  # forgets 6(a)(3)
    runs = [
        ExplanationRun(situation, passages, None, right),     # accepted at once, right
        ExplanationRun(situation, passages, "digit", right),  # accepted at the retry, right
        ExplanationRun(situation, passages, "digit", None),   # rejected twice: the template
        ExplanationRun(situation, passages, None, weak),      # accepted at once, but wrong for the situation
    ]
    summary = aggregate_q2(runs)
    assert summary.runs == 4
    assert summary.guard_first_pass == 0.5      # 2 of 4 had no code
    assert summary.model_correct == pytest.approx(2 / 3)  # 3 model texts, 2 right
    assert summary.final_correct_rate == 0.75   # right, right, template (right), weak (wrong) = 3 of 4
    assert summary.model_used_rate == 0.75      # 3 of 4 are the model's


def test_the_q2_aggregates_of_nothing_are_none():
    summary = aggregate_q2([])
    assert summary.runs == 0 and summary.guard_first_pass is None and summary.final_correct_rate is None


def test_the_report_totals_add_up_the_scenarios(capsys):
    code, _ = go(["--real", "--runs", "3"], FakeLlm(explanation_text("E1")), names=("A1", "E1"))
    out = capsys.readouterr().out
    # The one scripted text answers every call: for A1 it is not an allocation (a fallback), for E1 it is accepted.
    totals = [line for line in out.splitlines() if line.startswith("Total Q1")]
    assert totals and "runs=3" in totals[0]
    totals = [line for line in out.splitlines() if line.startswith("Total Q2")]
    assert totals and "runs=3" in totals[0] and "model_used_rate=1.00" in totals[0]


# ------------------------------------------------------------------------------------------------ Langfuse
@pytest.fixture
def made(monkeypatch):
    exporter = InMemorySpanExporter()
    client = RecordingLangfuse(
        public_key=f"pk-lf-test-{uuid.uuid4().hex}", secret_key=SECRET_KEY, base_url="http://127.0.0.1:9",
        environment="eval-real", tracer_provider=TracerProvider(), span_exporter=exporter,
    )
    client.recorded, client.exporter = [], exporter
    asked = []

    def fake_make_client(settings, mode):
        asked.append(mode)
        return client

    monkeypatch.setattr(runner, "make_client", fake_make_client)
    yield client, asked
    client.shutdown()


@pytest.fixture
def with_langfuse_settings(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-real-test-public")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-real-test-secret-never-printed-0123456789")
    monkeypatch.setenv("LANGFUSE_HOST", "https://us.cloud.langfuse.com")
    get_settings.cache_clear()


def test_with_langfuse_the_traces_go_to_eval_real_and_the_repeat_is_the_run(made, with_langfuse_settings, capsys):
    client, asked = made
    good = explanation_text("E1")
    code, _ = go(["--real", "--langfuse", "--runs", "2"], FakeLlm([good, good]), names=("E1",),
                 settings=fake_settings())
    out = capsys.readouterr().out
    assert code == 0 and asked == ["real"]
    client.flush()
    roots = [s for s in client.exporter.get_finished_spans() if s.name.startswith("eval-")]
    assert len(roots) == 2  # one trace per scenario run
    assert {attr(s, "langfuse.environment") for s in roots} == {"eval-real"}
    assert {attr(s, "langfuse.trace.name") for s in roots} == {"eval-real"}
    assert {attr(s, "langfuse.trace.metadata.repeat") for s in roots} == {"1", "2"}
    assert len(client.recorded) == 8  # 2 runs x 4 scores of a Q2 scenario
    assert all(c["environment"] == "eval-real" for c in client.recorded)
    assert "langfuse: sent 2 traces and 8 scores, environment eval-real, mode real." in out


def test_nothing_of_the_model_text_or_a_prompt_is_sent_to_langfuse(made, with_langfuse_settings, capsys):
    client, _ = made
    good = explanation_text("E1").replace("You may", f"{SENTINEL} You may", 1)
    go(["--real", "--langfuse", "--runs", "1"], FakeLlm([good]), names=("E1",))
    client.flush()
    everything = json.dumps([[{k: str(v) for k, v in s.attributes.items()} for s in
                              client.exporter.get_finished_spans()], client.recorded], default=str)
    assert SENTINEL not in everything and SENTINEL not in capsys.readouterr().out
    assert "candidates" not in everything


def test_langfuse_without_settings_stops_before_the_plan_and_any_call(capsys):
    code = main_real(["--real", "--langfuse"], llm_factory=boom_factory,
                     ask=lambda p: pytest.fail("asked"), is_terminal=terminal, settings=fake_settings())
    captured = capsys.readouterr()
    assert code == 2 and captured.out == ""
    lines = [line for line in captured.err.splitlines() if line.strip()]
    assert len(lines) == 1 and "Langfuse" in lines[0]


# ------------------------------------------------------------------------------------------------ offline is unchanged
def test_without_real_the_offline_run_is_unchanged_and_never_touches_the_real_mode(monkeypatch, capsys):
    def boom(*args, **kwargs):
        raise AssertionError("the real mode was started")

    monkeypatch.setattr(real_run, "main_real", boom)
    assert runner.main([]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[-1].startswith("23 scenarios: 23 passed, 0 failed")


def test_real_is_routed_to_the_real_mode_and_the_usage_names_both_forms(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(real_run, "main_real", lambda argv, **kw: seen.append(argv) or 0)
    assert runner.main(["--real", "--runs", "2"]) == 0 and seen == [["--real", "--runs", "2"]]
    assert runner.main(["--bogus"]) == 2
    err = capsys.readouterr().err
    assert "--real" in err and "--langfuse" in err and "--runs" in err and "--max-calls" in err
