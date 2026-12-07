"""The code fills the second choices an accepted model answer left out. FakeLlm only: no network, no model."""

from datetime import datetime, timezone
from decimal import Decimal

from app.allocation import AllocationCase, AllocationProblem, FlightKey, FlightSeats, allocate, check_allocation
from app.allocation_choice import choose_allocation
from app.llm import FakeLlm
from app.llm_allocation import CandidateFacts

UTC = timezone.utc
F1 = FlightKey(flight_number="9002", direction="D", scheduled_time=datetime(2026, 12, 22, 12, 0, tzinfo=UTC))
F2 = FlightKey(flight_number="9003", direction="D", scheduled_time=datetime(2026, 12, 23, 7, 0, tzinfo=UTC))
F3 = FlightKey(flight_number="9005", direction="D", scheduled_time=datetime(2026, 12, 23, 9, 0, tzinfo=UTC))


def problem_of(flights: dict, cases: list) -> AllocationProblem:
    # cases: (case_id, passengers, candidates, stake)
    return AllocationProblem(
        flights=[FlightSeats(flight=f, free=free) for f, free in flights.items()],
        cases=[AllocationCase(case_id=i, passenger_count=n, candidates=c, stake=Decimal(s)) for i, n, c, s in cases],
    )


def options_after(problem, answer):
    facts = {(c.case_id, f): CandidateFacts(exempt=True, same_day=True, shift_minutes=0)
             for c in problem.cases for f in c.candidates}
    choice = choose_allocation(problem, facts, FakeLlm([answer]))
    assert (choice.source, choice.attempts) == ("model", 1)
    assert check_allocation(problem, choice.allocation) == []
    return choice.allocation, {e.case_id: e.options for e in choice.allocation.cases}


def test_the_real_run_the_booking_with_9002_gets_9003_as_second():
    # Booking A (free cancellation) and B (non-refundable), 2 passengers each. The model gave one flight each.
    problem = problem_of({F1: 2, F2: 10}, [(1, 2, [F1, F2], 0), (2, 2, [F1, F2], 600)])

    _, options = options_after(problem, '{"cases":[{"case_id":1,"options":["F2"]},{"case_id":2,"options":["F1"]}]}')

    assert options == {1: [F2], 2: [F1, F2]}  # 9002 is full, so A gets no second


def test_the_models_own_choices_are_never_changed():
    # The model's second choice is F3, although F2 comes first in the case's candidates.
    problem = problem_of({F1: 4, F2: 4, F3: 4}, [(1, 2, [F1, F2, F3], 0)])

    _, options = options_after(problem, '{"cases":[{"case_id":1,"options":["F1","F3"]}]}')

    assert options == {1: [F1, F3]}


def test_the_added_second_is_never_the_first_flight():
    problem = problem_of({F1: 9}, [(1, 2, [F1], 0)])

    _, options = options_after(problem, '{"cases":[{"case_id":1,"options":["F1"]}]}')

    assert options == {1: [F1]}


def test_no_second_without_a_first_choice():
    # 3 passengers fit nowhere; 2 passengers fit on F1.
    problem = problem_of({F1: 2, F2: 1}, [(1, 3, [F1, F2], 0), (2, 2, [F1, F2], 0)])

    _, options = options_after(problem, '{"cases":[{"case_id":1,"options":[]},{"case_id":2,"options":["F1"]}]}')

    assert options == {1: [], 2: [F1]}


def test_the_models_second_choice_keeps_its_seats_before_the_code_adds_any():
    # F3 has 2 seats. The model gave them to case 2 as a second, although case 1 comes first in the order.
    problem = problem_of({F1: 2, F2: 2, F3: 2}, [(1, 2, [F1, F3], 900), (2, 2, [F2, F3], 0)])
    answer = '{"cases":[{"case_id":1,"options":["F1"]},{"case_id":2,"options":["F2","F3"]}]}'

    _, options = options_after(problem, answer)

    assert options == {1: [F1], 2: [F2, F3]}


def test_the_last_seats_go_in_the_priority_order():
    # Both lack a second and F3 takes one booking: the higher stake (case 2) gets it, although its id is higher.
    problem = problem_of({F1: 2, F2: 2, F3: 2}, [(1, 2, [F1, F3], 0), (2, 2, [F2, F3], 900)])

    allocation, options = options_after(
        problem, '{"cases":[{"case_id":1,"options":["F1"]},{"case_id":2,"options":["F2"]}]}')

    assert options == {1: [F1], 2: [F2, F3]}
    assert [e.turn for e in allocation.cases] == [e.turn for e in allocate(problem).cases]  # the holds' order


def test_with_no_priority_the_larger_booking_comes_first():
    problem = problem_of({F1: 1, F2: 2, F3: 2}, [(1, 1, [F1, F3], 0), (2, 2, [F2, F3], 0)])

    _, options = options_after(problem, '{"cases":[{"case_id":1,"options":["F1"]},{"case_id":2,"options":["F2"]}]}')

    assert options == {1: [F1], 2: [F2, F3]}
