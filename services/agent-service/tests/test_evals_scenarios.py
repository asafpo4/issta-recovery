"""The scenario data of the evals (18.3) is valid: plain data, readable, and consistent with the problem it describes."""

import json
import re

import pytest

from app.allocation import FlightKey
from app.evals.scenarios import (
    FLIGHT_KEYS,
    SCENARIOS,
    AllocationScenario,
    ExplanationScenario,
    scenario_by_name,
)
from app.llm import LlmError
from app.llm_allocation import parse_allocation

ALLOCATION = [s for s in SCENARIOS if isinstance(s, AllocationScenario)]
EXPLANATION = [s for s in SCENARIOS if isinstance(s, ExplanationScenario)]


def test_the_scenarios_are_there_in_the_order_of_the_plan_and_the_five_minimum_are_among_them():
    # A1 to A12 and E1 to E8 are the table of the plan; E9, E10 and E11 are the three added ones (a rejected first answer).
    assert [s.name for s in SCENARIOS] == ["A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8", "A9", "A10", "A11", "A12", "E1", "E2", "E3", "E4", "E5", "E6", "E7", "E8", "E9", "E10", "E11"]
    assert len(ALLOCATION) == 12 and len(EXPLANATION) == 11
    assert {"A2", "A3", "A9", "E1", "E8"} <= {s.name for s in SCENARIOS}  # the five minimum


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.name)
def test_every_scenario_says_what_is_special_which_question_and_what_is_expected(scenario):
    assert scenario.title.strip() and scenario.special.strip() and scenario.expected.strip()
    assert scenario.question in {"Q1", "Q2"}
    assert (scenario.question == "Q1") == isinstance(scenario, AllocationScenario)


def test_scenario_by_name_finds_one_and_refuses_an_unknown_name():
    assert scenario_by_name("A2").name == "A2"
    with pytest.raises(KeyError):
        scenario_by_name("A99")


def test_flight_names_are_flight_keys_in_time_order_so_the_names_are_the_prompt_labels():
    assert all(isinstance(key, FlightKey) for key in FLIGHT_KEYS.values())
    times = [FLIGHT_KEYS[name].scheduled_time for name in sorted(FLIGHT_KEYS)]
    assert times == sorted(times)  # F1 is the earliest: the prompt calls the flights F1, F2 in time order


@pytest.mark.parametrize("scenario", ALLOCATION, ids=lambda s: s.name)
def test_an_allocation_scenario_is_consistent(scenario):
    flights = {name for name, _ in scenario.free_seats}
    assert flights <= set(FLIGHT_KEYS) and len(flights) == len(scenario.free_seats)
    case_ids = [c.case_id for c in scenario.cases]
    assert len(set(case_ids)) == len(case_ids)
    for case in scenario.cases:
        assert case.passengers >= 1 and case.stake >= 0
        assert set(case.candidates) <= flights and len(set(case.candidates)) == len(case.candidates)
    assert set(scenario.expected_options) == set(case_ids)
    for answer in scenario.model_answers:
        if isinstance(answer, LlmError):  # a model call that fails (A12): no case ids, only a kind of error
            assert answer.kind in {"timeout", "access_denied", "bad_response", "other"}
        else:
            assert set(answer) <= set(case_ids)
    assert scenario.expected_source in {"model", "fallback"}
    assert (scenario.expected_reason is None) == (scenario.expected_source == "model")
    assert scenario.expected_attempts in {1, 2}
    assert len(scenario.model_answers) >= scenario.expected_attempts


@pytest.mark.parametrize("scenario", EXPLANATION, ids=lambda s: s.name)
def test_an_explanation_scenario_is_consistent(scenario):
    leg, alternatives, owed = scenario.situation
    assert leg in {"outbound", "return"} and isinstance(alternatives, bool) and isinstance(owed, bool)
    assert scenario.model_texts
    for text in scenario.model_texts:
        assert re.findall(r"\{([0-9a-z()]+)\}", text)  # it cites at least one section, by its id
        assert "[" not in text and "<" not in text  # the markers are made by the runner, never written here


def test_a9_is_the_overbooking_scenario_with_the_expected_result_of_the_plan():
    a9 = scenario_by_name("A9")
    assert (a9.expected_source, a9.expected_reason) == ("fallback", "check_failed")
    # Two cases of one passenger each, ONE free seat, and the scripted model gives it to both.
    assert dict(a9.free_seats) == {"F1": 1} and [c.passengers for c in a9.cases] == [1, 1]
    assert a9.model_answers[0] == {1: ("F1",), 2: ("F1",)}


def test_a_scripted_answer_is_json_the_parser_reads_so_the_scenario_tests_the_guardrail_and_not_the_parser():
    from app.evals.runner import answer_json, build_problem_of

    for scenario in ALLOCATION:
        problem = build_problem_of(scenario)
        for answer in scenario.model_answers:
            if isinstance(answer, LlmError):  # not a text: FakeLlm raises it
                continue
            json.loads(answer_json(answer))
            parse_allocation(answer_json(answer), problem)
