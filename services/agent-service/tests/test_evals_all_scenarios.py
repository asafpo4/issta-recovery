"""The 20 scenarios of the evals (18.8a): data, coverage, and that every expectation is checked for real.

No network and no model: the model is the scripted FakeLlm. The names, the questions and the expected results are
the table of the approved plan (PR 18).
"""

import re
from dataclasses import replace

import pytest

from app.allocation import allocate, check_allocation
from app.evals import runner
from app.evals.runner import ScenarioResult, answer_json, build_problem_of, run_all, run_scenario
from app.evals.scenarios import (
    FLIGHT_KEYS,
    SCENARIOS,
    AllocationScenario,
    ExplanationScenario,
    scenario_by_name,
)
from app.evals.scoring_explanation import SITUATIONS
from app.law import Situation
from app.llm import LlmError
from app.llm_allocation import parse_allocation

ALLOCATION = [s for s in SCENARIOS if isinstance(s, AllocationScenario)]
EXPLANATION = [s for s in SCENARIOS if isinstance(s, ExplanationScenario)]
NAMES = [f"A{n}" for n in range(1, 13)] + [f"E{n}" for n in range(1, 12)]

# The table of the plan: what each Q1 scenario must decide. (source, reason, model calls)
PLAN_Q1 = {
    "A1": ("model", None, 1),                   # plenty of seats: everyone gets two options
    "A2": ("model", None, 1),                   # scarce seat: the higher stake gets it
    "A3": ("fallback", "worse_coverage", 2),    # big booking vs two small: people before money
    "A4": ("model", None, 1),                   # identical cases, one seat: the lower id
    "A5": ("fallback", "check_failed", 2),      # all first choices before any second choice
    "A6": ("model", None, 1),                   # one case has no candidate
    "A7": ("model", None, 1),                   # no seats anywhere
    "A8": ("model", None, 1),                   # a party of 6, only 4 free
    "A9": ("fallback", "check_failed", 2),      # the model overbooks a flight
    "A10": ("fallback", "worse_coverage", 2),   # the model is valid but serves fewer
    "A11": ("model", None, 1),                  # the model is cheaper at the same coverage
    "A12": ("fallback", "llm_error:timeout", 1),  # the model times out
}
# The kinds the plan names, and the scenario that shows each. A person reads this to check the coverage.
Q1_KINDS = {
    "plenty of seats": "A1",
    "fairness: the higher stake first": "A2",
    "priority: people before money": "A3",
    "tie: identical cases, the lower id": "A4",
    "first choices before any second": "A5",
    "a case with no candidate": "A6",
    "no seats anywhere": "A7",
    "a party that does not fit": "A8",
    "the model overbooks": "A9",
    "the model serves fewer people": "A10",
    "the model is cheaper": "A11",
    "the model times out": "A12",
}


@pytest.fixture(scope="module")
def results():
    return {r.name: r for r in run_all()}


# ------------------------------------------------------------------------------------------------ the data
def test_the_twenty_three_scenarios_are_there_in_the_order_of_the_plan():
    # A1 to A12 and E1 to E8 are the table of the plan, E9, E10 and E11 are the three added ones.
    assert [s.name for s in SCENARIOS] == NAMES
    assert len(ALLOCATION) == 12 and len(EXPLANATION) == 11


def test_names_are_unique_and_scenario_by_name_finds_each():
    names = [s.name for s in SCENARIOS]
    assert len(set(names)) == len(names)
    for name in names:
        assert scenario_by_name(name).name == name


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.name)
def test_every_scenario_has_all_its_fields_and_a_known_question(scenario):
    assert scenario.question == ("Q1" if isinstance(scenario, AllocationScenario) else "Q2")
    for text in (scenario.title, scenario.special, scenario.expected):
        assert text.strip()
    assert scenario.special != scenario.expected


@pytest.mark.parametrize("scenario", ALLOCATION, ids=lambda s: s.name)
def test_allocation_scenario_data_is_consistent(scenario):
    flights = {name for name, _ in scenario.free_seats}
    assert flights <= set(FLIGHT_KEYS) and len(flights) == len(scenario.free_seats)
    case_ids = [c.case_id for c in scenario.cases]
    assert len(set(case_ids)) == len(case_ids) and case_ids
    for case in scenario.cases:
        assert set(case.candidates) <= flights and len(set(case.candidates)) == len(case.candidates)
        assert case.passengers >= 1 and case.stake >= 0
    assert set(scenario.expected_options) == set(case_ids)
    assert scenario.expected_source in ("model", "fallback")
    assert (scenario.expected_reason is None) == (scenario.expected_source == "model")
    assert 1 <= scenario.expected_attempts <= len(scenario.model_answers)
    for case_id, flights_ in scenario.expected_options.items():
        assert len(flights_) <= 2 and len(set(flights_)) == len(flights_)


@pytest.mark.parametrize("scenario", ALLOCATION, ids=lambda s: s.name)
def test_every_scenario_matches_the_table_of_the_plan(scenario):
    source, reason, attempts = PLAN_Q1[scenario.name]
    assert (scenario.expected_source, scenario.expected_reason, scenario.expected_attempts) == (source, reason, attempts)


@pytest.mark.parametrize("scenario", EXPLANATION, ids=lambda s: s.name)
def test_explanation_scenario_data_is_consistent(scenario):
    leg, alternatives, owed = scenario.situation
    assert leg in ("outbound", "return") and isinstance(alternatives, bool) and isinstance(owed, bool)
    assert scenario.model_texts and all(t.strip() for t in scenario.model_texts)


# ------------------------------------------------------------------------------------------------ coverage
def test_the_first_eight_explanation_scenarios_cover_all_eight_situations_once():
    # E9, E10 and E11 repeat a situation on purpose: they are about the guardrail, not about a new situation.
    situations = [Situation(*s.situation) for s in EXPLANATION[:8]]
    assert len(situations) == 8 and len(set(situations)) == 8
    assert set(situations) == set(SITUATIONS)


def test_the_explanation_scenarios_follow_the_plan_table_order():
    # E1..E4 outbound, E5..E8 return; inside a leg: replacement flights first, compensation owed first.
    expected = [
        ("outbound", True, True), ("outbound", True, False), ("outbound", False, True), ("outbound", False, False),
        ("return", True, True), ("return", True, False), ("return", False, True), ("return", False, False),
    ]
    assert [s.situation for s in EXPLANATION[:8]] == expected


def test_every_kind_of_the_plan_has_a_scenario_that_exists():
    assert len(set(Q1_KINDS.values())) == len(Q1_KINDS) == 12
    assert {scenario_by_name(name).question for name in Q1_KINDS.values()} == {"Q1"}


def test_the_kinds_really_show_in_the_data():
    by_name = {s.name: s for s in ALLOCATION}
    # plenty of seats: every case can get two options and the allocation gives them
    assert all(len(v) == 2 for v in by_name["A1"].expected_options.values())
    # a case with no candidate, and no seats anywhere
    assert any(not c.candidates for c in by_name["A6"].cases)
    assert all(free == 0 for _, free in by_name["A7"].free_seats)
    # a party that does not fit
    assert any(c.passengers > sum(f for _, f in by_name["A8"].free_seats) for c in by_name["A8"].cases)
    # a model that times out
    assert isinstance(by_name["A12"].model_answers[0], LlmError)
    # a tie: identical cases
    first, second = by_name["A4"].cases[:2]
    assert (first.passengers, first.stake, first.candidates) == (second.passengers, second.stake, second.candidates)


# ------------------------------------------------------------------------------------------------ the run
def test_the_runner_passes_all_twenty_three(results):
    assert len(results) == 23
    for name, result in results.items():
        assert result.passed, f"{name}: {result.failures}"


def test_main_exits_0_and_prints_twenty_three_rows(capsys):
    assert runner.main([]) == 0
    out = capsys.readouterr().out.splitlines()
    rows = [line for line in out if line.split() and line.split()[0] in set(NAMES)]
    assert [line.split()[0] for line in rows] == NAMES
    assert all(line.split()[2] == "PASS" for line in rows)
    assert out[-1].startswith("23 scenarios: 23 passed, 0 failed")


@pytest.mark.parametrize("name", [n for n in PLAN_Q1])
def test_the_result_of_each_allocation_scenario_is_the_expected_one(results, name):
    source, reason, attempts = PLAN_Q1[name]
    details = results[name].details
    assert (details["source"], details["reason"], details["attempts"]) == (source, reason, attempts)


# ------------------------------------------------------------------------------------------------ real triggers
# A fallback is expected only because the scripted answer REALLY triggers it in the real code. These tests look
# at the rule that fires, not at a value set by hand.
def _scripted(scenario: AllocationScenario, number: int):
    """The problem, and the allocation the real parser makes of the scripted answer number `number`."""
    problem = build_problem_of(scenario)
    return problem, parse_allocation(answer_json(scenario.model_answers[number]), problem)


def test_a9_overbooks_a_flight_by_the_rule_over_free_seats():
    problem, proposed = _scripted(scenario_by_name("A9"), 0)
    assert any(text.startswith("over free seats") for text in check_allocation(problem, proposed))


def test_a5_breaks_first_before_second_by_the_rule_seats_used_by_a_second_option():
    problem, proposed = _scripted(scenario_by_name("A5"), 0)
    violations = check_allocation(problem, proposed)
    assert any(text.startswith("left empty, seats used by a second option") for text in violations)
    assert not any(text.startswith("over free seats") for text in violations)  # it is the ONLY thing wrong


@pytest.mark.parametrize("name", ["A3", "A10"])
def test_the_worse_coverage_answers_are_valid_but_serve_fewer_people(name):
    from app.allocation import covered_passengers

    scenario = scenario_by_name(name)
    problem, proposed = _scripted(scenario, 0)
    assert check_allocation(problem, proposed) == []  # valid: only the coverage is worse
    assert covered_passengers(proposed, problem) < covered_passengers(allocate(problem), problem)


@pytest.mark.parametrize("name", ["A3", "A5", "A9", "A10", "A12"])
def test_a_fallback_scenario_stops_being_one_when_the_model_gives_the_fallbacks_own_answer(name):
    scenario = scenario_by_name(name)
    fallback = {e.case_id: tuple(
        next(n for n, k in FLIGHT_KEYS.items() if k == f) for f in e.options
    ) for e in allocate(build_problem_of(scenario)).cases}
    changed = replace(scenario, model_answers=(fallback, fallback))
    result = run_scenario(changed)
    assert result.details["source"] == "model"
    assert any("expected source fallback" in text for text in result.failures)


def test_a11_is_cheaper_than_the_fallback_at_the_same_coverage(results):
    scenario = scenario_by_name("A11")
    assert results["A11"].scores["cost_vs_fallback"] < 1
    assert results["A11"].scores["coverage_vs_fallback"] == 1
    assert results["A11"].details["options"] != {
        e.case_id: [n for n, k in FLIGHT_KEYS.items() if k in e.options]
        for e in allocate(build_problem_of(scenario)).cases
    }


def test_a11_stops_being_accepted_when_the_model_is_more_expensive():
    scenario = scenario_by_name("A11")
    case_id = scenario.cases[0].case_id
    # Now F2 is the one that costs compensation. The model still chooses F2 first, the fallback takes F1.
    costly = replace(scenario, model_answers=({case_id: ("F2", "F1")},) * 2, candidate_costs=((case_id, "F2", 300),))
    result = run_scenario(costly)
    assert result.details["reason"] == "worse_cost"


# ------------------------------------------------------------------------------------------------ explanations
@pytest.mark.parametrize("scenario", EXPLANATION[:8], ids=lambda s: s.name)
def test_each_explanation_text_passes_the_real_guardrail_first_try_and_is_correct(results, scenario):
    result = results[scenario.name]
    assert result.details["from_model"] == 1 and result.details["first_try"] is True
    assert result.details["problems"] == []
    assert result.scores["final_correct"] == 1 and result.scores["template_correct"] == 1
    assert result.scores["retrieval_complete"] == 1


@pytest.mark.parametrize("scenario", EXPLANATION[8:], ids=lambda s: s.name)
def test_the_rejected_texts_of_e9_and_e10_cite_sections_too(scenario):
    # Their problem is not a missing citation: every scripted text cites a section of the situation.
    assert all(re.findall(r"\{([0-9a-z()]+)\}", text) for text in scenario.model_texts)


@pytest.mark.parametrize("scenario", EXPLANATION[:8], ids=lambda s: s.name)
def test_each_explanation_text_cites_what_its_situation_needs(scenario):
    # Citations are written {6(a)(2)} in the data; the required ones of the situation are all there.
    from app.evals.scoring_explanation import REQUIRED_SECTIONS

    text = " ".join(scenario.model_texts)
    for section in REQUIRED_SECTIONS[Situation(*scenario.situation)]:
        assert "{" + section + "}" in text
    assert text.count("{") <= 3  # the guardrail allows three citations


def test_a_return_text_names_the_reduced_refund_and_an_outbound_one_does_not():
    for scenario in EXPLANATION[:8]:
        text = " ".join(scenario.model_texts)
        assert ("3(b)(2)" in text) == (scenario.situation[0] == "return")


# ------------------------------------------------------------------------------------------------ wrong expectations fail
def _wrong(scenario):
    """The same scenario with ONE expectation changed."""
    if isinstance(scenario, ExplanationScenario):
        return replace(scenario, expected_from_model=not scenario.expected_from_model)
    return replace(scenario, expected_attempts=scenario.expected_attempts + 1)


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.name)
def test_a_deliberately_wrong_expectation_fails_for_every_scenario(scenario):
    result = run_scenario(_wrong(scenario))
    assert not result.passed
    assert result.failures and result.failures[0].startswith("expected ")


@pytest.mark.parametrize("scenario", ALLOCATION, ids=lambda s: s.name)
def test_a_wrong_expected_source_or_option_fails(scenario):
    other = "model" if scenario.expected_source == "fallback" else "fallback"
    wrong_source = replace(scenario, expected_source=other, expected_reason=None if other == "model" else "check_failed")
    assert not run_scenario(wrong_source).passed
    case_id = scenario.cases[0].case_id
    shuffled = dict(scenario.expected_options)
    shuffled[case_id] = () if shuffled[case_id] else ("F1",)
    assert not run_scenario(replace(scenario, expected_options=shuffled)).passed


def test_a_wrong_expectation_makes_the_runner_exit_1(monkeypatch, capsys):
    monkeypatch.setattr(runner, "SCENARIOS", (_wrong(scenario_by_name("A10")), scenario_by_name("E1")))
    assert runner.main([]) == 1
    assert "A10: FAIL: expected attempts" in capsys.readouterr().out


def test_the_runner_still_reports_a_result_object_per_scenario(results):
    assert all(isinstance(r, ScenarioResult) for r in results.values())
    assert set(results) == set(NAMES)


def test_answer_json_and_parse_allocation_agree_on_every_scripted_answer():
    # A scripted answer must be readable by the real parser (a typo in the data would otherwise show as parse_error).
    for scenario in ALLOCATION:
        problem = build_problem_of(scenario)
        for answer in scenario.model_answers:
            if isinstance(answer, LlmError):
                continue
            parse_allocation(answer_json(answer), problem)


# ------------------------------------------------------------------------------------------------ E9 and E10
def _guardrail_codes(scenario: ExplanationScenario) -> list[str | None]:
    """The code of the REAL guardrail for each scripted text, in order (None: the text is accepted)."""
    from app.evals.runner import LAW_FILE, _with_markers
    from app.explain_guardrail import check_explanation
    from app.job_graph import MAX_PASSAGES, search_query
    from app.rag import FileRetriever

    passages = FileRetriever(LAW_FILE).search(search_query(Situation(*scenario.situation)), MAX_PASSAGES)
    return [check_explanation(_with_markers(text, passages), passages).code for text in scenario.model_texts]


def test_e9_first_text_is_rejected_by_a_real_guardrail_code_and_the_second_is_accepted():
    e9 = scenario_by_name("E9")
    assert _guardrail_codes(e9) == ["digit", None]
    assert "digit" in e9.expected  # the scenario text names the code


def test_e10_both_texts_are_rejected_by_real_guardrail_codes():
    e10 = scenario_by_name("E10")
    assert _guardrail_codes(e10) == ["commitment_word", "date_word"]
    assert "commitment_word" in e10.expected and "date_word" in e10.expected


def test_e10_has_exactly_the_calls_the_job_makes_and_both_are_used():
    from app.job_graph import MAX_ROUNDS

    assert MAX_ROUNDS == 2 and len(scenario_by_name("E10").model_texts) == 2 == len(scenario_by_name("E9").model_texts)


def test_e9_result_second_try_from_model_and_correct(results):
    result = results["E9"]
    assert result.details["from_model"] == 1 and result.details["first_try"] is False
    assert result.details["first_code"] == "digit"
    assert result.scores["from_model"] == 1 and result.scores["final_correct"] == 1
    assert result.passed and any("rejected: digit" in text for text in result.warnings)


def test_e10_result_is_the_template_and_it_is_correct(results):
    result = results["E10"]
    assert result.details["from_model"] == 0 and result.details["first_try"] is False
    assert result.details["first_code"] == "commitment_word"
    assert result.scores["from_model"] == 0
    assert result.scores["final_correct"] == 1 and result.scores["template_correct"] == 1
    assert result.passed


def test_the_printed_table_shows_first_try_no_for_e9_and_e10(capsys):
    assert runner.main([]) == 0
    rows = {line.split()[0]: line for line in capsys.readouterr().out.splitlines() if line.split()}
    assert "from_model=1 first_try=no" in rows["E9"]
    assert "from_model=0 first_try=no" in rows["E10"]
    for name in ("E1", "E2", "E3", "E4", "E5", "E6", "E7", "E8"):
        assert "first_try=yes" in rows[name]


def test_e9_stops_being_a_second_try_when_the_first_text_is_good():
    e9 = scenario_by_name("E9")
    good_first = replace(e9, model_texts=(e9.model_texts[1], e9.model_texts[1]))
    result = run_scenario(good_first)
    assert any("expected first_code digit" in text for text in result.failures)


def test_a_wrong_expected_first_code_fails_for_every_explanation_scenario():
    for scenario in EXPLANATION:
        wrong = replace(scenario, expected_first_code="no_citation" if scenario.expected_first_code != "no_citation" else None)
        result = run_scenario(wrong)
        assert any(text.startswith("expected first_code") for text in result.failures), scenario.name
