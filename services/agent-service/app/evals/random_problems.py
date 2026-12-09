"""Random allocation problems (18.8c): `python -m app.evals --random [--problems N] [--seed S]`.

Offline: no model, no network, no settings, no clock. Two checks over many small random problems, made with the REAL
types of app/allocation.py:

Part 1, the fallback. The real allocate() and the real score functions of scoring_allocation.py. HARD (a miss is a
bug in allocate): valid, first_before_second = 0, stable. REPORTED: coverage_vs_optimal (allocate is greedy, so it is
sometimes below the best possible; we know that), and the problems with an unexcused priority inversion.

Part 2, the checker. For each problem, RANDOM_ALLOCATIONS random allocations, many of them wrong on purpose (a flight
that is not a candidate, a flight the problem does not have, a flight twice, a case twice or missing, too many
seats). The real check_allocation judges each one. A SMALL INDEPENDENT checker (independent_check, plain code, it does
not call check_allocation) decides only "is a flight overbooked, or does a case have a flight that is not its
candidate". HARD property: whenever independent_check says yes, check_allocation must NOT return an empty list: it
must never accept an overbooked or non-candidate allocation. The other direction is not tested here.

REPRODUCE: every problem is made from (seed, index) alone, with its own random.Random("seed:index"), so a failure
that prints "problem 17 (seed 2026)" can be made again with problem_at(2026, 17). The random allocations use
random.Random("seed:index:k"). The module never touches the global random state and never reads the clock.

Exit codes: 0 all HARD checks pass, 1 one failed, 2 a bad option (nothing runs).
"""

import random
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.allocation import (
    Allocation,
    AllocationCase,
    AllocationProblem,
    CaseAllocation,
    FlightKey,
    FlightSeats,
    allocate,
    check_allocation,
)
from app.allocation_choice import AllocationChoice
from app.evals import runner
from app.evals.scoring_allocation import score_allocation

DEFAULT_PROBLEMS = 200
MAX_PROBLEMS = 10_000
DEFAULT_SEED = 2026  # fixed: the same command prints the same output
MAX_SEED = 2**31 - 1
RANDOM_ALLOCATIONS = 5  # K: random allocations per problem
MAX_FAIL_LINES = 10  # how many FAIL lines are printed before "and N more"

# The limits of a problem. Small, so that optimal_coverage can try every way: 6 cases that all list 4 flights are
# 5**6 = 15,625 ways, far below MAX_BRUTE_FORCE (200,000).
CASES = (2, 6)
FLIGHTS = (1, 4)
FREE_SEATS = (0, 6)
PARTY = (1, 4)
STAKE_STEP = 50  # stakes are 0, 50, ... 1000 NIS
STAKE_MAX = 1000

FIRST_FLIGHT = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)  # a fixed moment: no clock is read
GHOST = FlightKey(flight_number="GHOST", direction="D", scheduled_time=FIRST_FLIGHT)  # not in any problem


class UsageError(Exception):
    """The command line is wrong."""


@dataclass(frozen=True)
class Options:
    problems: int
    seed: int


def _whole_number(text: str, low: int, high: int) -> int:
    if not (text.isascii() and text.isdigit()) or not low <= int(text) <= high:
        raise UsageError
    return int(text)


def parse_args(argv: list[str]) -> Options:
    """The options of --random. Raises UsageError for anything else (nothing runs then)."""
    if "--random" not in argv:
        raise UsageError
    seen: set[str] = set()
    problems, seed = DEFAULT_PROBLEMS, DEFAULT_SEED
    i = 0
    while i < len(argv):
        flag = argv[i]
        if flag in seen or flag not in ("--random", "--problems", "--seed"):
            raise UsageError
        seen.add(flag)
        if flag != "--random":
            i += 1
            if i >= len(argv):
                raise UsageError
            if flag == "--problems":
                problems = _whole_number(argv[i], 1, MAX_PROBLEMS)
            else:
                seed = _whole_number(argv[i], 0, MAX_SEED)
        i += 1
    return Options(problems, seed)


# ------------------------------------------------------------------------------------------------ the generator
def problem_at(seed: int, index: int) -> AllocationProblem:
    """The problem number `index` of this seed. It depends on nothing else, so it can be made again alone."""
    rng = random.Random(f"{seed}:{index}")
    flights = [
        FlightSeats(
            flight=FlightKey(flight_number=f"R{n + 1}", direction="D", scheduled_time=FIRST_FLIGHT + timedelta(hours=n)),
            free=rng.randint(*FREE_SEATS),
        )
        for n in range(rng.randint(*FLIGHTS))
    ]
    keys = [f.flight for f in flights]
    cases = [
        AllocationCase(
            case_id=case_id,
            passenger_count=rng.randint(*PARTY),
            # A random subset of the flights, in a random order (the order is the traveler's ranking). It may be empty.
            candidates=rng.sample(keys, rng.randint(0, len(keys))),
            stake=Decimal(rng.randrange(0, STAKE_MAX + 1, STAKE_STEP)),
        )
        for case_id in range(1, rng.randint(*CASES) + 1)
    ]
    return AllocationProblem(flights=flights, cases=cases)


def _pick_flight(rng: random.Random, problem: AllocationProblem, case: AllocationCase) -> FlightKey:
    roll = rng.random()
    if roll < 0.70 and case.candidates:
        return rng.choice(case.candidates)  # most of the time a candidate
    if roll < 0.97:
        return rng.choice([f.flight for f in problem.flights])  # a flight of the problem, maybe not a candidate
    return GHOST  # a flight the problem does not have


def random_allocation(rng: random.Random, problem: AllocationProblem) -> Allocation:
    """A random allocation, often wrong: 0 to 2 options per case, a case sometimes missing or listed twice, a flight
    sometimes twice in one case, and sometimes a flight that is not a candidate or not in the problem."""
    entries = []
    for case in problem.cases:
        if rng.random() < 0.10:
            continue  # a missing case
        options = [_pick_flight(rng, problem, case) for _ in range(rng.randint(0, 2))]
        if len(options) == 2 and rng.random() < 0.15:
            options[1] = options[0]  # the same flight twice
        entries.append(CaseAllocation(case_id=case.case_id, options=options))
        if rng.random() < 0.05:
            entries.append(CaseAllocation(case_id=case.case_id, options=list(options)))  # a case listed twice
    return Allocation(cases=entries)


# ------------------------------------------------------------------------------------------------ the checker
def independent_check(problem: AllocationProblem, allocation: Allocation) -> bool:
    """True when a flight gets more passengers than it has free seats, or a case gets a flight that is not one of its
    candidates (a flight the problem does not have counts too). Plain code, written again on purpose: it shares
    nothing with the checker it is used to test. Every option of every entry counts."""
    free = {f.flight: f.free for f in problem.flights}
    candidates = {c.case_id: set(c.candidates) for c in problem.cases}
    passengers = {c.case_id: c.passenger_count for c in problem.cases}
    used: dict = {}
    for entry in allocation.cases:
        for flight in entry.options:
            if entry.case_id in candidates and flight not in candidates[entry.case_id]:
                return True
            used[flight] = used.get(flight, 0) + passengers.get(entry.case_id, 0)
    return any(count > free.get(flight, 0) for flight, count in used.items())


# ------------------------------------------------------------------------------------------------ the run
@dataclass
class Findings:
    problems: int = 0
    valid: int = 0
    first_before_second_ok: int = 0
    stable: int = 0
    coverage: list = field(default_factory=list)
    unexcused: int = 0
    checked: int = 0
    accepted: int = 0
    kinds: Counter = field(default_factory=Counter)
    failures: list = field(default_factory=list)  # (check name, text) in the order they were found
    property_violations: int = 0


def run_random(options: Options) -> Findings:
    found = Findings(problems=options.problems)
    for index in range(options.problems):
        problem = problem_at(options.seed, index)
        # The reason of the choice is not used by the scores: only its allocation is read.
        scores = score_allocation(problem, AllocationChoice(allocate(problem), "fallback", "unexpected"))
        found.valid += scores["valid"]
        found.first_before_second_ok += scores["first_before_second"] == 0
        found.stable += scores["stable"]
        found.coverage.append(scores["coverage_vs_optimal"])
        found.unexcused += scores["priority_inversions_unexcused"] > 0
        where = f"problem {index} (seed {options.seed})"
        if scores["valid"] != 1:
            found.failures.append(("valid", f"{where}: valid={scores['valid']}"))
        if scores["first_before_second"] != 0:
            found.failures.append(("first_before_second", f"{where}: first_before_second={scores['first_before_second']}"))
        if scores["stable"] != 1:
            found.failures.append(("stable", f"{where}: stable={scores['stable']}"))

        for k in range(RANDOM_ALLOCATIONS):
            candidate = random_allocation(random.Random(f"{options.seed}:{index}:{k}"), problem)
            violations = check_allocation(problem, candidate)
            found.checked += 1
            found.accepted += not violations
            found.kinds.update(text.split(":")[0] for text in violations)  # the fixed prefix only
            if independent_check(problem, candidate) and not violations:
                found.property_violations += 1
                found.failures.append(("property", f"allocation {k} of {where}: accepted but overbooked or not a candidate"))
    return found


def _share(count: int, total: int) -> str:
    return f"{100 * count / total:.1f}% ({count} of {total})"


def _hard(found: Findings, check: str, text: str) -> str:
    failed = any(name == check for name, _ in found.failures)
    return f"HARD: {text} ... {'FAIL' if failed else 'PASS'}"


def print_report(found: Findings, options: Options) -> None:
    n = found.problems
    line = "  {:<32}{}"
    print(f"Random allocation problems: {n} problems, seed {options.seed}, {RANDOM_ALLOCATIONS} random allocations each")
    print("Part 1. The fallback allocate()")
    print(line.format("valid", _share(found.valid, n)))
    print(line.format("first_before_second = 0", _share(found.first_before_second_ok, n)))
    print(line.format("stable", _share(found.stable, n)))
    exact = sum(1 for c in found.coverage if c == 1.0)
    print(line.format("coverage_vs_optimal",
                      f"mean {sum(found.coverage) / n:.2f}  min {min(found.coverage):.2f}  "
                      f"exactly optimal {_share(exact, n)}"))
    print(line.format("unexcused priority inversions", f"{found.unexcused} of {n} problems"))
    print("Part 2. check_allocation on random allocations")
    print(f"  checked {found.checked}, accepted as valid {found.accepted}, rejected {found.checked - found.accepted}")
    print(f"  property violations (accepted, but overbooked or not a candidate)  {found.property_violations}")
    print("  violation kinds found: " + (", ".join(f"{kind}={count}" for kind, count in sorted(found.kinds.items())) or "none"))
    for _, text in found.failures[:MAX_FAIL_LINES]:
        print(f"FAIL: {text}")
    if len(found.failures) > MAX_FAIL_LINES:
        print(f"... and {len(found.failures) - MAX_FAIL_LINES} more failures")
    print(_hard(found, "valid", "the fallback is always valid"))
    print(_hard(found, "first_before_second", "the fallback has first choices before second"))
    print(_hard(found, "stable", "the fallback is stable"))
    print(_hard(found, "property", "check_allocation never accepts an overbooked or non-candidate allocation"))


def main_random(argv: list[str]) -> int:
    try:
        options = parse_args(argv)
    except UsageError:
        print(runner.USAGE, file=sys.stderr)
        return 2
    found = run_random(options)
    print_report(found, options)
    return 1 if found.failures else 0
