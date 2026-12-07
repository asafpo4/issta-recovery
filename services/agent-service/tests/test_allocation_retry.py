"""One retry with feedback when a model answer is rejected. FakeLlm only: no network, no model, no AWS."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.allocation import AllocationCase, AllocationProblem, FlightKey, FlightSeats, allocate
from app.allocation_choice import choose_allocation
from app.llm import FakeLlm, LlmError
from app.llm_allocation import CandidateFacts, CaseFacts, build_prompt

UTC = timezone.utc
F1 = FlightKey(flight_number="9002", direction="D", scheduled_time=datetime(2026, 12, 22, 12, 0, tzinfo=UTC))
F2 = FlightKey(flight_number="9003", direction="D", scheduled_time=datetime(2026, 12, 23, 7, 0, tzinfo=UTC))

# The real failure: two bookings of 2 both get the flight with 2 free seats.
OVERBOOKED = '{"cases":[{"case_id":1,"options":["F1"]},{"case_id":2,"options":["F1"]}]}'
GOOD = '{"cases":[{"case_id":1,"options":["F2"]},{"case_id":2,"options":["F1"]}]}'
LEFT_OUT = '{"cases":[{"case_id":1,"options":[]},{"case_id":2,"options":["F1"]}]}'


def problem() -> AllocationProblem:
    return AllocationProblem(
        flights=[FlightSeats(flight=F1, free=2), FlightSeats(flight=F2, free=10)],
        cases=[
            AllocationCase(case_id=1, passenger_count=2, candidates=[F1, F2]),
            AllocationCase(case_id=2, passenger_count=2, candidates=[F1, F2]),
        ],
    )


def facts(costs=None) -> dict:
    costs = costs or {}
    return {
        (case.case_id, flight): CandidateFacts(
            exempt=True, same_day=True, shift_minutes=0, hotel_cost=Decimal(costs.get((case.case_id, flight), 0))
        )
        for case in problem().cases
        for flight in case.candidates
    }


def choose(llm, the_facts=None, case_facts=None):
    return choose_allocation(problem(), the_facts or facts(), llm, case_facts)


def test_bad_then_good_is_accepted_from_the_model():
    llm = FakeLlm([OVERBOOKED, GOOD])

    choice = choose(llm)

    assert (choice.source, choice.reason, choice.attempts) == ("model", None, 2)
    assert [e.options for e in choice.allocation.cases] == [[F2], [F1, F2]]  # the code added the second
    assert len(llm.prompts) == 2


def test_good_at_once_is_one_attempt():
    llm = FakeLlm([GOOD])

    choice = choose(llm)

    assert (choice.source, choice.attempts, len(llm.prompts)) == ("model", 1, 1)


@pytest.mark.parametrize("second, reason", [
    (OVERBOOKED, "check_failed"),
    ("not json", "parse_error"),
])
def test_bad_twice_falls_back_with_the_second_reason(second, reason):
    llm = FakeLlm([OVERBOOKED, second, GOOD])  # a third answer is never asked

    choice = choose(llm)

    assert (choice.source, choice.reason, choice.attempts) == ("fallback", reason, 2)
    assert choice.allocation == allocate(problem())
    assert len(llm.prompts) == 2


@pytest.mark.parametrize("kind", ["timeout", "access_denied", "bad_response", "other"])
def test_no_retry_after_a_call_error(kind):
    llm = FakeLlm([LlmError(kind), GOOD])

    choice = choose(llm)

    assert (choice.reason, choice.attempts, len(llm.prompts)) == (f"llm_error:{kind}", 1, 1)


def test_a_call_error_on_the_retry_is_the_reason():
    llm = FakeLlm([OVERBOOKED, LlmError("timeout"), GOOD])

    choice = choose(llm)

    assert (choice.reason, choice.attempts, len(llm.prompts)) == ("llm_error:timeout", 2, 2)


def test_no_retry_after_a_prompt_error():
    llm = FakeLlm([GOOD])
    broken = facts()
    del broken[(1, F1)]

    choice = choose(llm, broken)

    assert (choice.reason, choice.attempts, llm.prompts) == ("prompt_error", 0, [])


def test_the_retry_prompt_is_the_prompt_plus_the_answer_and_the_violation_with_labels():
    llm = FakeLlm([OVERBOOKED, GOOD])

    choose(llm)

    first, retry = llm.prompts
    assert first == build_prompt(problem(), facts())
    assert retry.startswith(first)
    added = retry[len(first):]
    assert OVERBOOKED in added
    assert "over free seats: flight F1" in added
    # Labels only: no flight number, date, time or other detail of the flight.
    for secret in ("9002", "9003", "2026", "12:00"):
        assert secret not in retry


@pytest.mark.parametrize("first, words", [
    ("hello", "could not be read"),
    (LEFT_OUT, "left empty"),
])
def test_the_retry_says_what_was_wrong(first, words):
    llm = FakeLlm([first, GOOD])

    choose(llm)

    assert words in llm.prompts[1][len(llm.prompts[0]):]


def test_worse_coverage_and_worse_cost_are_retried_too():
    # One flight of 3 seats, bookings of 3 and 2: giving it to the 2 is legal but serves fewer.
    small = AllocationProblem(
        flights=[FlightSeats(flight=F1, free=3)],
        cases=[AllocationCase(case_id=1, passenger_count=3, candidates=[F1]),
               AllocationCase(case_id=2, passenger_count=2, candidates=[F1])],
    )
    plain = {(c.case_id, F1): CandidateFacts(exempt=True, same_day=True, shift_minutes=0) for c in small.cases}
    llm = FakeLlm(['{"cases":[{"case_id":1,"options":[]},{"case_id":2,"options":["F1"]}]}',
                   '{"cases":[{"case_id":1,"options":["F1"]},{"case_id":2,"options":[]}]}'])
    choice = choose_allocation(small, plain, llm)
    assert (choice.source, choice.attempts) == ("model", 2)
    assert "fewer passengers" in llm.prompts[1][len(llm.prompts[0]):]

    # Case 1 pays 600 on F1: giving it F1 costs more than the code's plan.
    dear = facts({(1, F1): 600})
    money = {i: CaseFacts(free_cancel=False, no_flight_cost=Decimal(900), no_flight_hotel_cost=Decimal(0))
             for i in (1, 2)}
    cheapest_first = AllocationProblem(
        flights=problem().flights,
        cases=[AllocationCase(case_id=1, passenger_count=2, candidates=[F2, F1]), problem().cases[1]],
    )
    llm = FakeLlm(['{"cases":[{"case_id":1,"options":["F1"]},{"case_id":2,"options":["F2"]}]}', GOOD])
    choice = choose_allocation(cheapest_first, dear, llm, money)
    assert (choice.source, choice.attempts) == ("model", 2)
    assert "cost more" in llm.prompts[1][len(llm.prompts[0]):]


def test_a_very_long_answer_is_cut_in_the_retry_prompt():
    llm = FakeLlm(["x" * 50_000, GOOD])

    choose(llm)

    assert len(llm.prompts[1]) - len(llm.prompts[0]) < 5_000


def test_the_prompt_asks_for_a_seat_self_check():
    text = build_prompt(problem(), facts())

    assert "CHECK BEFORE YOU ANSWER" in text
    assert "first and second" in text
    assert 'a flight with "free" 2 takes only one booking of 2 passengers' in text
