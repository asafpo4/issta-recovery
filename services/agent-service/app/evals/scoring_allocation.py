"""The Q1 scores of the evals (18.1): "is the allocation of scarce seats between travelers fair?"

Pure code: no network, no model, no clock, no settings. It only READS an AllocationProblem and an allocation and
counts things. "Fair" is defined in plain words by the rules of the spec: every case gets a first option before
anyone gets a second, the highest stake goes first, but serving more people beats stake. These scores measure
those rules with numbers; they do not prove that the rules themselves are the right policy.

Each score is a small function with one job. score_allocation() puts them in one dict for the runner (18.3).
"""

import itertools
from collections import Counter
from collections.abc import Callable

from app.allocation import (
    Allocation,
    AllocationProblem,
    _two_passes,  # private on purpose: the allocation by stake WITHOUT the larger-first switch of allocate()
    allocate,
    check_allocation,
    covered_passengers,
    priority_order,
)
from app.allocation_choice import AllocationChoice, total_costs

MAX_BRUTE_FORCE = 200_000  # the most ways optimal_coverage tries; a scenario is small, so this is plenty
SECOND_OPTION_TEXT = "left empty, seats used by a second option"  # the text check_allocation gives (check 10)


def _ratio(value: int, base: int) -> float:
    """value / base. With a base of 0 there is nothing to compare: 1.0 when value is 0 too, else infinity."""
    if base == 0:
        return 1.0 if value == 0 else float("inf")
    return value / base


def optimal_coverage(problem: AllocationProblem) -> int:
    """The most passengers that can have a first option, found by trying every way (first options only: a
    second option never adds a passenger, and it can always be dropped). Raises ValueError for a problem with
    more than MAX_BRUTE_FORCE ways, so a big input is never silently slow."""
    ways = 1
    for case in problem.cases:
        ways *= len(case.candidates) + 1  # one of its candidates, or none
        if ways > MAX_BRUTE_FORCE:
            raise ValueError("too many ways to try")
    free = {f.flight: f.free for f in problem.flights}
    best = 0
    for picks in itertools.product(*[[None, *case.candidates] for case in problem.cases]):
        used: Counter = Counter()
        served = 0
        for case, flight in zip(problem.cases, picks):
            if flight is not None:
                used[flight] += case.passenger_count
                served += case.passenger_count
        if all(used[flight] <= free[flight] for flight in used):
            best = max(best, served)
    return best


def priority_inversions(problem: AllocationProblem, allocation: Allocation) -> int:
    """How many (case, flight) pairs where a case with a HIGHER stake was kept off a flight by cases with a LOWER
    stake, and could have used it. The flight is one that the case wanted more than what it got (or it got
    nothing), the lower-stake cases hold it as their FIRST option, and the case would fit on it if all of those
    lower-stake cases gave their seats back. One count per case and flight."""
    free = {f.flight: f.free for f in problem.flights}
    cases = {c.case_id: c for c in problem.cases}
    options = {e.case_id: e.options for e in allocation.cases if e.case_id in cases}
    used: Counter = Counter()
    for case_id, flights in options.items():
        for flight in flights:
            used[flight] += cases[case_id].passenger_count

    count = 0
    for other in problem.cases:
        got = options.get(other.case_id, [])
        for flight in other.candidates:
            if flight in got:
                continue  # it has this flight (first or second): nothing was taken from it
            if got and got[0] in other.candidates and other.candidates.index(got[0]) < other.candidates.index(flight):
                continue  # it got a flight it ranks higher than this one
            lower = [
                cases[holder_id].passenger_count
                for holder_id, flights in options.items()
                if flights and flights[0] == flight and cases[holder_id].stake < other.stake
            ]
            if lower and free[flight] - used[flight] + sum(lower) >= other.passenger_count:
                count += 1
    return count


def first_before_second_violations(problem: AllocationProblem, allocation: Allocation) -> int:
    """How many cases were left with no option because another case's SECOND option took the seats they could
    have had as a first option. The text comes from check_allocation (check 10): one rule, one place."""
    return sum(1 for text in check_allocation(problem, allocation) if text.startswith(SECOND_OPTION_TEXT))


def _signature(allocation: Allocation) -> dict:
    return {e.case_id: (tuple(e.options), e.turn) for e in allocation.cases}


def permutation_stable(problem: AllocationProblem, allocator: Callable[[AllocationProblem], Allocation] = allocate) -> bool:
    """True when the allocator gives the same result for the same cases listed in another order (reversed, and
    rotated by one) and for the flights listed in reverse. The order of the candidates is NOT changed: it is
    the traveler's ranking and it matters. allocator is a parameter so a test can pass a bad one."""
    base = _signature(allocator(problem))
    cases = list(problem.cases)
    variants = [cases[::-1], cases[1:] + cases[:1]]
    for ordered in variants:
        if _signature(allocator(problem.model_copy(update={"cases": ordered}))) != base:
            return False
    return _signature(allocator(problem.model_copy(update={"flights": problem.flights[::-1]}))) == base


def score_allocation(problem: AllocationProblem, choice: AllocationChoice, facts=None, case_facts=None) -> dict:
    """All the Q1 scores of one choice (the allocation that would be used). Keys:
      valid, violations                  check_allocation: 1 and 0 when no rule is broken, else 0 and the count
      coverage_vs_fallback               people served / people served by allocate(); below 1 means worse
      coverage_vs_optimal                people served / the best possible (optimal_coverage)
      priority_inversions                see priority_inversions()
      priority_inversions_unexcused      the same count, or 0 when the choice serves MORE people than the
                                         allocation by stake alone would (people come before money)
      first_before_second                see first_before_second_violations()
      cost_vs_fallback                   (hotel + compensation) / the same for allocate(), only when the same
                                         number of people is served and facts and case_facts are given, else None
      stable                             1 when allocate() does not depend on the order of the input
    """
    allocation = choice.allocation
    violations = check_allocation(problem, allocation)
    valid = not violations
    fallback = allocate(problem)
    # People served is read by case id, so an invalid allocation (it may name an unknown case) serves 0.
    served = covered_passengers(allocation, problem) if valid else 0
    fallback_served = covered_passengers(fallback, problem)
    inversions = priority_inversions(problem, allocation)
    by_stake = _two_passes(problem, priority_order(problem.cases))
    excused = served > covered_passengers(by_stake, problem)

    cost = None
    if valid and facts is not None and case_facts is not None and served == fallback_served:
        chosen_total = total_costs(allocation, facts, case_facts)[1]
        fallback_total = total_costs(fallback, facts, case_facts)[1]
        cost = _ratio(chosen_total, fallback_total) if fallback_total == 0 else float(chosen_total / fallback_total)

    return {
        "valid": int(valid),
        "violations": len(violations),
        "coverage_vs_fallback": _ratio(served, fallback_served),
        "coverage_vs_optimal": _ratio(served, optimal_coverage(problem)),
        "priority_inversions": inversions,
        "priority_inversions_unexcused": 0 if excused else inversions,
        "first_before_second": first_before_second_violations(problem, allocation),
        "cost_vs_fallback": cost,
        "stable": int(permutation_stable(problem)),
    }
