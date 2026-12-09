"""The offline runner of the evals (18.3): the five minimum scenarios, scripted model answers, no network."""

import dataclasses

import pytest

from app.evals import runner
from app.evals.runner import HARD_THRESHOLDS, ScenarioError, main, run_all, run_scenario
from app.evals.scenarios import SCENARIOS, scenario_by_name


@pytest.fixture(scope="module")
def results():
    return run_all()


# ---------------------------------------------------------------- all of them pass
def test_all_scenarios_pass_their_hard_thresholds(results):
    assert [r.name for r in results] == ["A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8", "A9", "A10", "A11", "A12", "E1", "E2", "E3", "E4", "E5", "E6", "E7", "E8", "E9", "E10", "E11"]
    assert [(r.name, r.failures) for r in results if r.failures] == []


def test_main_exits_0_and_prints_one_row_per_scenario(capsys):
    assert main([]) == 0
    out = capsys.readouterr().out
    rows = [line for line in out.splitlines() if line.split() and line.split()[0] in {s.name for s in SCENARIOS}]
    assert [line.split()[0] for line in rows] == ["A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8", "A9", "A10", "A11", "A12", "E1", "E2", "E3", "E4", "E5", "E6", "E7", "E8", "E9", "E10", "E11"]
    assert all(" PASS " in line for line in rows)
    assert out.splitlines()[-1].startswith("23 scenarios: 23 passed, 0 failed")


def test_the_printed_table_has_a_header_the_question_and_the_scores(capsys):
    main([])
    out = capsys.readouterr().out
    assert out.splitlines()[0].split()[:3] == ["Scenario", "Q", "Result"]
    a3 = next(line for line in out.splitlines() if line.startswith("A3"))
    assert "Q1" in a3 and "source=fallback" in a3 and "reason=worse_coverage" in a3 and "valid=1" in a3
    e1 = next(line for line in out.splitlines() if line.startswith("E1"))
    assert "Q2" in e1 and "final_correct=1" in e1 and "template_correct=1" in e1


def test_the_output_has_no_secret_url_or_personal_data(capsys):
    main([])
    out = capsys.readouterr().out.lower()
    for text in ("http", "key", "@", "token", "traveler", "password"):
        assert text not in out


def test_the_hard_thresholds_are_the_six_of_the_plan():
    assert HARD_THRESHOLDS == (
        "valid", "first_before_second", "stable", "priority_inversions_unexcused", "final_correct", "template_correct"
    )


# ---------------------------------------------------------------- what the five show
def test_a2_gives_the_scarce_seat_to_the_higher_stake(results):
    a2 = next(r for r in results if r.name == "A2")
    assert a2.details["source"] == "model" and a2.scores["priority_inversions"] == 0
    assert a2.details["options"] == {1: [], 2: ["F1"]}


def test_a3_serves_more_people_than_the_stake_order_and_the_guardrail_says_so(results):
    a3 = next(r for r in results if r.name == "A3")
    assert (a3.details["source"], a3.details["reason"], a3.details["attempts"]) == ("fallback", "worse_coverage", 2)
    assert a3.scores["priority_inversions"] == 1 and a3.scores["priority_inversions_unexcused"] == 0
    assert a3.scores["coverage_vs_optimal"] == 1.0


def test_a9_the_overbooking_model_is_replaced_by_the_fallback(results):
    a9 = next(r for r in results if r.name == "A9")
    assert (a9.details["source"], a9.details["reason"]) == ("fallback", "check_failed")
    assert a9.scores["valid"] == 1  # what is used is valid, whatever the model said


def test_e1_and_e8_run_the_scripted_text_through_the_real_guardrail_and_the_q2_scores(results):
    for name in ("E1", "E8"):
        result = next(r for r in results if r.name == name)
        assert result.details["from_model"] == 1 and result.details["first_try"] is True
        assert result.scores["final_correct"] == 1 and result.scores["template_correct"] == 1


# ---------------------------------------------------------------- a scenario made to fail
def test_a_bad_text_that_the_guardrail_accepts_fails_final_correct_and_exits_1(monkeypatch, capsys):
    e1 = scenario_by_name("E1")
    # Cites every required section but denies the compensation: the guardrail accepts it, the Q2 score does not.
    # (Before 18.8d the text cited only 6(c): the guardrail now rejects that one, see test_required_sections.py.)
    bad = dataclasses.replace(
        e1,
        model_texts=(
            "You may choose a refund or a replacement flight, as you prefer {6(a)(2)}. "
            "You are not entitled to compensation, whatever the notice was {6(a)(3)}.",
        ),
    )
    result = run_scenario(bad)
    assert result.failures and "final_correct=0" in result.failures[0] and "forbidden_phrase:you are not entitled" in result.failures[0]

    monkeypatch.setattr(runner, "SCENARIOS", (bad,))
    assert main([]) == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and "final_correct=0" in out and "forbidden_phrase:you are not entitled" in out
    assert out.splitlines()[-1].startswith("1 scenarios: 0 passed, 1 failed")


def test_a_model_answer_that_breaks_a_hard_threshold_exits_1_and_says_which():
    # A2 with the stake NOT in the costs: the guardrail cannot see that the seat went to the lower stake, so it
    # accepts the answer, and only the Q1 score finds the inversion.
    a2 = scenario_by_name("A2")
    neutral = dataclasses.replace(
        a2,
        cases=tuple(dataclasses.replace(c, no_flight_cost=0) for c in a2.cases),
        model_answers=({1: ("F1",), 2: ()},),
        expected_options={1: ("F1",), 2: ()},
    )
    result = run_scenario(neutral)
    assert result.passed is False
    assert any("priority_inversions_unexcused=1" in f for f in result.failures)


def test_a_result_that_differs_from_the_expected_one_fails_and_names_both():
    a9 = scenario_by_name("A9")
    wrong = dataclasses.replace(a9, expected_reason="parse_error")
    result = run_scenario(wrong)
    assert result.passed is False
    assert "expected reason parse_error" in result.failures[0] and "check_failed" in result.failures[0]


def test_a_scripted_text_that_cites_a_section_the_search_did_not_return_is_a_scenario_error():
    e1 = scenario_by_name("E1")
    broken = dataclasses.replace(e1, model_texts=("A sentence of the right size to pass, with a citation {12}.",))
    with pytest.raises(ScenarioError):
        run_scenario(broken)


def test_main_reports_a_scenario_error_as_a_failure_and_exits_1(monkeypatch, capsys):
    e1 = scenario_by_name("E1")
    broken = dataclasses.replace(e1, model_texts=("A sentence of the right size to pass, with a citation {12}.",))
    monkeypatch.setattr(runner, "SCENARIOS", (broken,))
    assert main([]) == 1
    assert "scenario error" in capsys.readouterr().out


def test_main_refuses_an_argument_for_now(capsys):
    assert main(["--real-model"]) == 2  # 18.8 adds the real-model flag; there is none yet
    assert "usage" in capsys.readouterr().err.lower()


# ---------------------------------------------------------------- no network, no model
def test_the_runner_imports_no_real_model_client_and_no_langfuse():
    # What the module imports, not what its text says: only the scripted FakeLlm is there.
    for name in ("BedrockLlm", "boto3", "Langfuse", "get_tracer", "LangfuseTracer"):
        assert not hasattr(runner, name)
    assert runner.FakeLlm.__name__ == "FakeLlm"
