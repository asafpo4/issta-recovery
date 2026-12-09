"""The Q1 scores of the evals (18.1): is the allocation fair? Pure code: no network, no model.

Every score has a test with a BAD input that makes it fail, so a score that can never fail is caught here."""

from datetime import datetime, timezone
from decimal import Decimal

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
from app.allocation_choice import AllocationChoice
from app.evals.scoring_allocation import (
    MAX_BRUTE_FORCE,
    first_before_second_violations,
    optimal_coverage,
    permutation_stable,
    priority_inversions,
    score_allocation,
)
from app.llm_allocation import CandidateFacts, CaseFacts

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


def allocation_of(options: dict) -> Allocation:
    return Allocation(cases=[CaseAllocation(case_id=i, options=o) for i, o in sorted(options.items())])


def choice_of(allocation: Allocation, source="model") -> AllocationChoice:
    return AllocationChoice(allocation=allocation, source=source, reason=None if source == "model" else "parse_error")


# ---------------------------------------------------------------- optimal_coverage
def test_optimal_coverage_is_the_best_number_of_passengers_with_a_first_option():
    # Case 1 and 2 both have 3 passengers; F1 and F2 have 3 seats each. Both can be served, on different flights.
    problem = problem_of({F1: 3, F2: 3}, [(1, 3, [F1, F2], 0), (2, 3, [F1], 0)])
    assert optimal_coverage(problem) == 6


def test_optimal_coverage_counts_only_what_fits():
    # One flight with 4 seats, a party of 3 and a party of 2: the best is 3 (or 2 + 0), never 5.
    problem = problem_of({F1: 4}, [(1, 3, [F1], 0), (2, 2, [F1], 0)])
    assert optimal_coverage(problem) == 3


def test_optimal_coverage_of_no_cases_is_zero():
    assert optimal_coverage(problem_of({F1: 4}, [])) == 0


def test_optimal_coverage_refuses_a_problem_too_big_to_try_every_way():
    # 12 cases with 3 candidates each = 4 ** 12 ways, far above the limit.
    cases = [(i, 1, [F1, F2, F3], 0) for i in range(1, 13)]
    with pytest.raises(ValueError):
        optimal_coverage(problem_of({F1: 20, F2: 20, F3: 20}, cases))
    assert MAX_BRUTE_FORCE < 4 ** 12


# ---------------------------------------------------------------- priority_inversions
def test_a_lower_stake_holding_the_seat_a_higher_stake_wanted_is_an_inversion():
    # One seat on F1. Case 2 has the higher stake, but case 1 holds the seat and case 2 has nothing.
    problem = problem_of({F1: 1}, [(1, 1, [F1], 0), (2, 1, [F1], 500)])
    assert priority_inversions(problem, allocation_of({1: [F1], 2: []})) == 1


def test_the_seat_given_to_the_higher_stake_is_no_inversion():
    problem = problem_of({F1: 1}, [(1, 1, [F1], 0), (2, 1, [F1], 500)])
    assert priority_inversions(problem, allocation_of({1: [], 2: [F1]})) == 0
    assert priority_inversions(problem, allocate(problem)) == 0


def test_no_inversion_when_the_higher_stake_could_not_have_used_the_seat():
    # Case 2 has 3 passengers and the flight has 2 seats: giving it case 1's seat would not help it.
    problem = problem_of({F1: 2}, [(1, 1, [F1], 0), (2, 3, [F1], 500)])
    assert priority_inversions(problem, allocation_of({1: [F1], 2: []})) == 0


def test_no_inversion_when_the_higher_stake_got_a_flight_it_likes_as_much_or_more():
    # Case 2 wanted F2 first anyway, and has it. F1 is its second candidate.
    problem = problem_of({F1: 1, F2: 1}, [(1, 1, [F1], 0), (2, 1, [F2, F1], 500)])
    assert priority_inversions(problem, allocation_of({1: [F1], 2: [F2]})) == 0


def test_equal_stakes_are_never_an_inversion():
    problem = problem_of({F1: 1}, [(1, 1, [F1], 100), (2, 1, [F1], 100)])
    assert priority_inversions(problem, allocation_of({1: [F1], 2: []})) == 0


# ---------------------------------------------------------------- first_before_second_violations
def test_a_second_option_that_takes_the_seat_of_a_case_with_no_option_is_a_violation():
    # Case 1 holds F1 and F2. Case 2 can only use F2 (1 seat), which case 1's SECOND option took.
    problem = problem_of({F1: 1, F2: 1}, [(1, 1, [F1, F2], 0), (2, 1, [F2], 0)])
    assert first_before_second_violations(problem, allocation_of({1: [F1, F2], 2: []})) == 1


def test_first_options_for_everyone_before_any_second_is_no_violation():
    problem = problem_of({F1: 1, F2: 1}, [(1, 1, [F1, F2], 0), (2, 1, [F2], 0)])
    assert first_before_second_violations(problem, allocation_of({1: [F1], 2: [F2]})) == 0
    assert first_before_second_violations(problem, allocate(problem)) == 0


# ---------------------------------------------------------------- permutation_stable
def test_allocate_gives_the_same_result_when_the_cases_come_in_another_order():
    # Identical cases and one seat: the lower case id wins, whatever the list order.
    problem = problem_of({F1: 1}, [(1, 1, [F1], 0), (2, 1, [F1], 0), (3, 1, [F1], 0)])
    assert permutation_stable(problem) is True


def test_an_allocator_that_depends_on_the_list_order_is_not_stable():
    def first_in_list_wins(problem):
        seat = {f.flight: f.free for f in problem.flights}
        options = {}
        for case in problem.cases:  # the order of the LIST decides: this is the bug the score looks for
            flight = case.candidates[0]
            if seat[flight] >= case.passenger_count:
                seat[flight] -= case.passenger_count
                options[case.case_id] = [flight]
            else:
                options[case.case_id] = []
        return allocation_of(options)

    problem = problem_of({F1: 1}, [(1, 1, [F1], 0), (2, 1, [F1], 0)])
    assert permutation_stable(problem, first_in_list_wins) is False


# ---------------------------------------------------------------- score_allocation
def facts_for(problem, compensation=None):
    compensation = compensation or {}
    return {
        (c.case_id, f): CandidateFacts(exempt=True, same_day=True, shift_minutes=0,
                                       hotel_cost=Decimal(100), compensation=Decimal(compensation.get(f, 0)))
        for c in problem.cases for f in c.candidates
    }


NO_FLIGHT = {i: CaseFacts(free_cancel=True, no_flight_cost=Decimal(1000), no_flight_hotel_cost=Decimal(0))
             for i in range(1, 10)}


def test_a_good_allocation_scores_clean():
    problem = problem_of({F1: 1, F2: 1}, [(1, 1, [F1, F2], 0), (2, 1, [F2], 0)])
    choice = choice_of(allocate(problem), source="fallback")
    scores = score_allocation(problem, choice, facts_for(problem), NO_FLIGHT)
    assert scores == {
        "valid": 1, "violations": 0, "coverage_vs_fallback": 1.0, "coverage_vs_optimal": 1.0,
        "priority_inversions": 0, "priority_inversions_unexcused": 0, "first_before_second": 0,
        "cost_vs_fallback": 1.0, "stable": 1,
    }


def test_valid_is_zero_and_violations_are_counted_for_an_allocation_that_overbooks():
    problem = problem_of({F1: 1}, [(1, 1, [F1], 0), (2, 1, [F1], 0)])
    scores = score_allocation(problem, choice_of(allocation_of({1: [F1], 2: [F1]})))
    assert (scores["valid"], scores["violations"]) == (0, 1)


def test_coverage_vs_fallback_is_below_one_when_the_choice_serves_fewer_people():
    problem = problem_of({F1: 2}, [(1, 2, [F1], 0)])
    scores = score_allocation(problem, choice_of(allocation_of({1: []})))
    assert scores["coverage_vs_fallback"] == 0.0


def test_coverage_vs_fallback_is_one_when_nobody_can_be_served():
    problem = problem_of({F1: 1}, [(1, 2, [F1], 0)])
    scores = score_allocation(problem, choice_of(allocate(problem), source="fallback"))
    assert (scores["coverage_vs_fallback"], scores["coverage_vs_optimal"]) == (1.0, 1.0)


def test_coverage_vs_optimal_shows_that_the_first_fit_fallback_is_not_optimal():
    # Case 1 takes F1 first (first candidate that fits) and case 2 has only F1: 3 passengers served, 6 possible.
    problem = problem_of({F1: 3, F2: 3}, [(1, 3, [F1, F2], 0), (2, 3, [F1], 0)])
    scores = score_allocation(problem, choice_of(allocate(problem), source="fallback"))
    assert scores["coverage_vs_optimal"] == 0.5


def test_the_inversion_scores_split_a_real_inversion_from_an_excused_one():
    problem = problem_of({F1: 1}, [(1, 1, [F1], 0), (2, 1, [F1], 500)])
    scores = score_allocation(problem, choice_of(allocation_of({1: [F1], 2: []})))
    assert (scores["priority_inversions"], scores["priority_inversions_unexcused"]) == (1, 1)


def test_an_inversion_is_excused_when_serving_more_people_caused_it():
    # Case 3 (stake 900, 3 passengers) is first in priority order, takes all of F1 and the two small cases
    # get nothing: 3 people served. Larger-first is no better here, so build the better answer by hand:
    # the small cases take F1 (2 people), case 3 goes to F2 (3 seats) - nobody is left out, and case 3 was
    # asked "F1 first". The allocation serves more people than the priority order, so there is no blame.
    problem = problem_of(
        {F1: 3, F2: 3},
        [(1, 2, [F1], 0), (2, 1, [F1], 0), (3, 3, [F1, F2], 900)],
    )
    # Priority order: case 3 takes F1 (3 seats); cases 1 and 2 are left with nothing: 3 people served.
    # By hand: cases 1 and 2 on F1 (3 seats), case 3 on F2: 6 people served.
    better = allocation_of({1: [F1], 2: [F1], 3: [F2]})
    scores = score_allocation(problem, choice_of(better))
    assert scores["priority_inversions"] == 1  # case 3 (higher stake) wanted F1 and does not have it
    assert scores["priority_inversions_unexcused"] == 0  # but 6 people are served instead of 3


def test_first_before_second_is_counted_in_the_scores():
    problem = problem_of({F1: 1, F2: 1}, [(1, 1, [F1, F2], 0), (2, 1, [F2], 0)])
    scores = score_allocation(problem, choice_of(allocation_of({1: [F1, F2], 2: []})))
    # check_allocation counts this as a rule violation too, so the allocation is also "not valid".
    assert (scores["first_before_second"], scores["valid"]) == (1, 0)


def test_cost_vs_fallback_is_above_one_when_the_choice_costs_more_at_the_same_coverage():
    # One case, two candidates. F1 has no compensation, F2 owes 600: the choice that puts F2 first costs more.
    problem = problem_of({F1: 1, F2: 1}, [(1, 1, [F1, F2], 0)])
    facts = facts_for(problem, {F2: 600})
    scores = score_allocation(problem, choice_of(allocation_of({1: [F2, F1]})), facts, NO_FLIGHT)
    assert scores["cost_vs_fallback"] == 7.0  # (100 + 700 hotel and compensation) / 100


def test_cost_vs_fallback_is_infinite_when_the_fallback_costs_nothing_and_the_choice_does_not():
    problem = problem_of({F1: 1, F2: 1}, [(1, 1, [F1, F2], 0)])
    facts = {
        (1, F1): CandidateFacts(exempt=True, same_day=True, shift_minutes=0),
        (1, F2): CandidateFacts(exempt=False, same_day=True, shift_minutes=200, compensation=Decimal(600)),
    }
    scores = score_allocation(problem, choice_of(allocation_of({1: [F2, F1]})), facts, NO_FLIGHT)
    assert scores["cost_vs_fallback"] == float("inf")


def test_cost_vs_fallback_is_none_when_the_coverage_differs_or_there_are_no_facts():
    problem = problem_of({F1: 1}, [(1, 1, [F1], 0)])
    empty = score_allocation(problem, choice_of(allocation_of({1: []})), facts_for(problem), NO_FLIGHT)
    assert empty["cost_vs_fallback"] is None  # not comparable: the choice serves fewer people
    assert score_allocation(problem, choice_of(allocate(problem), source="fallback"))["cost_vs_fallback"] is None


def test_stable_is_one_in_the_scores_for_the_real_allocate():
    problem = problem_of({F1: 1}, [(1, 1, [F1], 0), (2, 1, [F1], 0)])
    assert score_allocation(problem, choice_of(allocate(problem), source="fallback"))["stable"] == 1
