"""Tests of the guardrail (6.3): choose_allocation uses the model's allocation only when it is valid
and covers at least as many passengers as allocate(); in every other case it uses allocate().

Plain data and FakeLlm only: no network, no model, no AWS.
"""

import logging
from dataclasses import FrozenInstanceError
from datetime import datetime, timezone

import pytest

from app.allocation import (
    Allocation,
    AllocationCase,
    AllocationProblem,
    CaseAllocation,
    FlightKey,
    FlightSeats,
    allocate,
)
from app.allocation_choice import REASON_CODES, AllocationChoice, choose_allocation, covered_passengers
from app.llm import FakeLlm, LlmError
from app.llm_allocation import CandidateFacts, build_prompt

UTC = timezone.utc
T1 = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)  # 6H201 = F1
T2 = datetime(2026, 12, 8, 14, 0, tzinfo=UTC)  # 6H305 = F2
F1 = FlightKey(flight_number="6H201", direction="D", scheduled_time=T1)
F2 = FlightKey(flight_number="6H305", direction="D", scheduled_time=T2)
MARKER = "SECRET-MODEL-TEXT"
VALID_EXAMPLE = '{"cases":[{"case_id":11,"options":["F1"]},{"case_id":12,"options":["F1","F2"]}]}'


def example_problem() -> AllocationProblem:
    # F1 has 6 seats, F2 has 3. Case 11 has 4 passengers, case 12 has 2. allocate() gives 11:[F1], 12:[F1,F2].
    return AllocationProblem(
        flights=[FlightSeats(flight=F1, free=6), FlightSeats(flight=F2, free=3)],
        cases=[
            AllocationCase(case_id=11, passenger_count=4, candidates=[F1, F2]),
            AllocationCase(case_id=12, passenger_count=2, candidates=[F1, F2]),
        ],
    )


def facts_for(problem: AllocationProblem) -> dict:
    # Plain facts for every candidate of every case: the facts do not affect the guardrail, only the prompt.
    return {
        (case.case_id, flight): CandidateFacts(exempt=False, same_day=True, shift_minutes=0)
        for case in problem.cases
        for flight in case.candidates
    }


def problem_with(flights: dict, cases: list) -> AllocationProblem:
    # flights: {FlightKey: free}; cases: [(case_id, passengers, [FlightKey, ...]), ...]
    return AllocationProblem(
        flights=[FlightSeats(flight=f, free=free) for f, free in flights.items()],
        cases=[AllocationCase(case_id=cid, passenger_count=pc, candidates=cands) for cid, pc, cands in cases],
    )


def choose(problem, answer):
    llm = FakeLlm(answer)
    return choose_allocation(problem, facts_for(problem), llm), llm


class CountingFailure:
    """A model that raises the given exception, and counts the calls."""

    def __init__(self, error: BaseException):
        self.error = error
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        raise self.error


# ---------- the model's answer is used when it is valid and covers as much ----------


def test_a_good_model_answer_is_used():
    problem = example_problem()

    choice, llm = choose(problem, VALID_EXAMPLE)

    assert choice.source == "model"
    assert choice.reason is None
    assert choice.allocation == Allocation(cases=[
        CaseAllocation(case_id=11, options=[F1]),
        CaseAllocation(case_id=12, options=[F1, F2]),
    ])
    assert llm.prompts == [build_prompt(problem, facts_for(problem))]  # one call, with the prompt of 6.2


def test_a_different_answer_with_the_same_coverage_is_used():
    # Case 11 takes F1 and case 12 takes F2 (the code then adds F1 as its second). Legal, and it covers 6 passengers,
    # the same as allocate(), so it is used. Its text differs from allocate()'s answer, and that is the point.
    problem = example_problem()

    choice, _ = choose(problem, '{"cases":[{"case_id":11,"options":["F1"]},{"case_id":12,"options":["F2"]}]}')

    assert choice.source == "model"
    assert choice.allocation != allocate(problem)


def test_a_better_legal_answer_is_used():
    # Flight A has 4 seats. Cases P (3 passengers), Q and R (2 each). allocate() gives P the flight: 3 covered.
    # The model gives Q and R the flight: 4 covered. That is legal, and it is better, so it is used.
    a = F1
    problem = problem_with({a: 4}, [(1, 3, [a]), (2, 2, [a]), (3, 2, [a])])
    assert covered_passengers(allocate(problem), problem) == 3

    choice, _ = choose(problem, '{"cases":[{"case_id":1,"options":[]},{"case_id":2,"options":["F1"]},{"case_id":3,"options":["F1"]}]}')

    assert choice.source == "model"
    assert covered_passengers(choice.allocation, problem) == 4


# ---------- every violation falls back ----------


@pytest.mark.parametrize(
    "answer",
    [
        '{"cases":[{"case_id":11,"options":["F1"]},{"case_id":11,"options":[]},{"case_id":12,"options":[]}]}',  # duplicate case
        '{"cases":[{"case_id":11,"options":["F1"]}]}',  # missing case 12
        '{"cases":[{"case_id":11,"options":["F1","F2","F1"]},{"case_id":12,"options":[]}]}',  # too many options
        '{"cases":[{"case_id":11,"options":["F1","F1"]},{"case_id":12,"options":[]}]}',  # same flight twice
        '{"cases":[{"case_id":11,"options":["F2"]},{"case_id":12,"options":["F2"]}]}',  # over the seats of F2
        '{"cases":[{"case_id":11,"options":[]},{"case_id":12,"options":["F1"]}]}',  # left empty, seats were free
    ],
    ids=["duplicate", "missing", "too-many", "same-twice", "over-seats", "left-empty-free"],
)
def test_a_model_answer_with_a_violation_falls_back(answer):
    problem = example_problem()

    choice, _ = choose(problem, answer)

    assert choice.source == "fallback"
    assert choice.reason == "check_failed"
    assert choice.allocation == allocate(problem)


def test_a_case_left_empty_because_a_second_option_took_its_seats_falls_back():
    # Case 11 (4 passengers) can only take F2 (4 seats). Case 12 takes F1 first and F2 second: F2 has 2 seats
    # left after that, so case 11 is not left empty by seats, and no seat test applies. Its only candidate F2 has
    # 4 seats and no first choice on it, so a first option was possible: this is check 10.
    f1, f2 = F1, F2
    problem = problem_with({f1: 2, f2: 4}, [(11, 4, [f2]), (12, 2, [f1, f2])])

    choice, _ = choose(problem, '{"cases":[{"case_id":11,"options":[]},{"case_id":12,"options":["F1","F2"]}]}')

    assert choice.source == "fallback"
    assert choice.reason == "check_failed"


# ---------- an answer that parses but covers fewer passengers falls back ----------


def test_an_answer_that_covers_fewer_passengers_falls_back_as_worse_coverage():
    # One flight with 3 seats. Case X (3 passengers) and case Y (2). allocate() gives X the seats: 3 covered.
    # The model gives Y the seats: legal, but only 2 covered.
    problem = problem_with({F1: 3}, [(1, 3, [F1]), (2, 2, [F1])])
    assert covered_passengers(allocate(problem), problem) == 3

    choice, _ = choose(problem, '{"cases":[{"case_id":1,"options":[]},{"case_id":2,"options":["F1"]}]}')

    assert choice.source == "fallback"
    assert choice.reason == "worse_coverage"
    assert choice.allocation == allocate(problem)


# ---------- every LlmError kind falls back ----------


@pytest.mark.parametrize("kind", ["timeout", "access_denied", "bad_response", "other"])
def test_each_llm_error_kind_falls_back(kind):
    problem = example_problem()

    choice, _ = choose(problem, LlmError(kind, "SOMETHING"))

    assert choice.source == "fallback"
    assert choice.reason == f"llm_error:{kind}"
    assert choice.allocation == allocate(problem)


def test_a_model_with_no_script_falls_back_as_other():
    problem = example_problem()

    choice = choose_allocation(problem, facts_for(problem), FakeLlm())

    assert choice.reason == "llm_error:other"


# ---------- text that cannot be read falls back ----------


@pytest.mark.parametrize(
    "answer",
    [
        "I think case 11 should take F1.",  # prose
        "",  # empty
        '{"cases":[{"case_id":"11","options":["F1"]}]}',  # wrong type
        '{"cases":[{"case_id":99,"options":["F1"]}]}',  # unknown case
        '{"cases":[{"case_id":11,"options":["F9"]}]}',  # unknown flight label
    ],
    ids=["prose", "empty", "wrong-type", "unknown-case", "unknown-label"],
)
def test_unparsable_text_falls_back_as_parse_error(answer):
    problem = example_problem()

    choice, _ = choose(problem, answer)

    assert choice.source == "fallback"
    assert choice.reason == "parse_error"
    assert choice.allocation == allocate(problem)


# ---------- other cases ----------


def test_an_exception_from_the_model_path_falls_back_as_unexpected():
    problem = example_problem()

    choice = choose_allocation(problem, facts_for(problem), CountingFailure(RuntimeError("boom")))

    assert choice.source == "fallback"
    assert choice.reason == "unexpected"
    assert choice.allocation == allocate(problem)


@pytest.mark.parametrize("error", [KeyError("x"), ValueError("y"), TypeError("z")])
def test_several_kinds_of_unexpected_error_fall_back(error):
    problem = example_problem()

    choice = choose_allocation(problem, facts_for(problem), CountingFailure(error))

    assert choice.reason == "unexpected"


def test_keyboard_interrupt_is_not_swallowed():
    problem = example_problem()

    with pytest.raises(KeyboardInterrupt):
        choose_allocation(problem, facts_for(problem), CountingFailure(KeyboardInterrupt()))


def test_facts_that_do_not_match_fall_back_as_prompt_error_without_a_call():
    problem = example_problem()
    facts = facts_for(problem)
    del facts[(12, F2)]
    llm = FakeLlm(VALID_EXAMPLE)

    choice = choose_allocation(problem, facts, llm)

    assert choice.reason == "prompt_error"
    assert choice.allocation == allocate(problem)
    assert llm.prompts == []  # no call when the prompt cannot be built


def test_no_cases_means_no_model_call():
    problem = AllocationProblem(flights=[FlightSeats(flight=F1, free=3)], cases=[])
    llm = FakeLlm(VALID_EXAMPLE)

    choice = choose_allocation(problem, {}, llm)

    assert choice.source == "fallback"
    assert choice.reason == "no_cases"
    assert choice.allocation == Allocation(cases=[])
    assert llm.prompts == []


def test_a_bad_answer_is_asked_again_only_once():
    problem = example_problem()
    llm = FakeLlm(["not json", "not json", VALID_EXAMPLE])  # the third answer would be good, but is never asked

    choice = choose_allocation(problem, facts_for(problem), llm)

    assert choice.reason == "parse_error"
    assert len(llm.prompts) == 2


def test_the_fallback_equals_allocate_for_every_reason():
    problem = example_problem()
    answers = [
        LlmError("timeout"),
        "not json",
        '{"cases":[{"case_id":11,"options":[]},{"case_id":12,"options":["F1"]}]}',
        '{"cases":[{"case_id":11,"options":["F1","F2","F1"]}]}',
    ]
    for answer in answers:
        choice, _ = choose(problem, answer)
        assert choice.allocation == allocate(problem)


def test_every_reason_is_a_fixed_code():
    problem = example_problem()
    seen = set()
    for answer in [LlmError("bad_response"), "x", '{"cases":[{"case_id":11,"options":[]}]}', VALID_EXAMPLE]:
        choice, _ = choose(problem, answer)
        seen.add(choice.reason)
    seen.add(choose_allocation(problem, {}, FakeLlm(VALID_EXAMPLE)).reason)  # prompt_error
    seen.add(choose_allocation(problem, facts_for(problem), CountingFailure(RuntimeError())).reason)

    assert None in seen  # the good answer has no reason at all
    assert (seen - {None}) <= set(REASON_CODES)


def test_the_reason_codes_are_the_agreed_list():
    assert REASON_CODES == (
        "llm_error:timeout",
        "llm_error:access_denied",
        "llm_error:bad_response",
        "llm_error:other",
        "prompt_error",
        "parse_error",
        "check_failed",
        "worse_coverage",
        "worse_cost",
        "no_cases",
        "unexpected",
    )


# ---------- no model text in the reason, the result or the log ----------


def test_no_model_text_reaches_the_reason_or_the_log(caplog):
    problem = example_problem()
    hostile = f'{{"cases":[{{"case_id":{MARKER},"options":["{MARKER}"]}}]}}'

    with caplog.at_level(logging.DEBUG):
        choice, _ = choose(problem, hostile)
        choose_allocation(problem, facts_for(problem), CountingFailure(RuntimeError(MARKER)))

    assert MARKER not in (choice.reason or "")
    text = "\n".join(record.getMessage() for record in caplog.records)
    assert MARKER not in text
    assert "6H201" not in text and "6H305" not in text


def test_the_log_holds_the_reason_code_only(caplog):
    with caplog.at_level(logging.WARNING):
        choose(example_problem(), LlmError("timeout"))

    assert [r.getMessage() for r in caplog.records] == ["allocation fell back: llm_error:timeout"]


def test_the_log_of_an_unexpected_error_adds_only_the_class_name(caplog):
    with caplog.at_level(logging.WARNING):
        choose_allocation(example_problem(), facts_for(example_problem()), CountingFailure(KeyError("SECRET")))

    messages = [r.getMessage() for r in caplog.records]
    assert messages == ["allocation fell back: unexpected (KeyError)"]


def test_a_good_answer_logs_nothing(caplog):
    with caplog.at_level(logging.WARNING):
        choose(example_problem(), VALID_EXAMPLE)

    assert caplog.records == []


# ---------- covered_passengers and the result type ----------


def test_covered_passengers_counts_the_cases_with_an_option():
    problem = example_problem()
    allocation = Allocation(cases=[CaseAllocation(case_id=11, options=[F1]), CaseAllocation(case_id=12, options=[])])

    assert covered_passengers(allocation, problem) == 4


def test_the_result_is_frozen():
    choice = AllocationChoice(allocation=Allocation(cases=[]), source="fallback", reason="no_cases")

    with pytest.raises(FrozenInstanceError):
        choice.source = "model"
