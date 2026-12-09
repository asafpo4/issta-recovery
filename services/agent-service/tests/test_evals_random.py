"""The random allocation problems of the evals (18.8c): `python -m app.evals --random [--problems N] [--seed S]`.

Offline, no model, no network. A broken allocator or checker is put in by monkeypatch, to show that the run can fail.
"""

import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app import allocation as allocation_module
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
from app.evals import random_problems, real_run, runner
from app.evals.random_problems import (
    DEFAULT_PROBLEMS,
    DEFAULT_SEED,
    RANDOM_ALLOCATIONS,
    independent_check,
    main_random,
    parse_args,
    problem_at,
    random_allocation,
)
from app.evals.scoring_allocation import MAX_BRUTE_FORCE, optimal_coverage, permutation_stable

T0 = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)


def run(argv, capsys):
    code = main_random(argv)
    return code, capsys.readouterr()


def key(n: int) -> FlightKey:
    return FlightKey(flight_number=f"T{n}", direction="D", scheduled_time=T0)


def tiny(free: int = 1, passengers: int = 1, candidates: tuple = (1,)) -> AllocationProblem:
    return AllocationProblem(
        flights=[FlightSeats(flight=key(1), free=free), FlightSeats(flight=key(2), free=free)],
        cases=[AllocationCase(case_id=1, passenger_count=passengers, candidates=[key(n) for n in candidates])],
    )


# ------------------------------------------------------------------------------------------------ the generator
def test_the_defaults_are_200_problems_and_a_fixed_seed():
    options = parse_args(["--random"])
    assert (options.problems, options.seed) == (DEFAULT_PROBLEMS, DEFAULT_SEED) == (200, DEFAULT_SEED)
    assert RANDOM_ALLOCATIONS == 5


def test_the_same_seed_and_index_give_the_same_problem_and_another_seed_another():
    assert problem_at(7, 3) == problem_at(7, 3)
    assert problem_at(7, 3) != problem_at(8, 3)
    assert problem_at(7, 3) != problem_at(7, 4)


def test_a_problem_does_not_depend_on_the_others_so_it_can_be_reproduced_from_its_seed_and_index():
    first = [problem_at(5, i) for i in range(10)]
    second = problem_at(5, 9)  # asked alone
    assert first[9] == second


def test_the_generator_uses_no_global_random_state(monkeypatch):
    import random

    def boom(*args, **kwargs):
        raise AssertionError("the global random state was used")

    for name in ("random", "randint", "choice", "shuffle", "sample", "uniform", "seed"):
        monkeypatch.setattr(random, name, boom)
    problem_at(1, 1)
    random_allocation(random.Random("x"), problem_at(1, 1))  # the module's own seeded Random only


def test_the_generator_never_reads_the_clock():
    source = Path(random_problems.__file__).read_text()
    assert "datetime.now" not in source and "time.time" not in source and "utcnow" not in source
    assert "import random\n" in source and "random.Random(" in source
    assert not re.search(r"(?<!rng)\brandom\.(randint|choice|random|shuffle|sample|seed|uniform)\(", source)


PROBLEMS = [problem_at(DEFAULT_SEED, i) for i in range(DEFAULT_PROBLEMS)]


def test_every_problem_is_a_real_allocation_problem_inside_the_limits():
    for problem in PROBLEMS:
        assert isinstance(problem, AllocationProblem)
        assert 2 <= len(problem.cases) <= 6
        assert 1 <= len(problem.flights) <= 4
        flights = {f.flight for f in problem.flights}
        assert len(flights) == len(problem.flights)
        assert all(0 <= f.free <= 6 for f in problem.flights)
        for case in problem.cases:
            assert 1 <= case.passenger_count <= 4
            assert set(case.candidates) <= flights and len(set(case.candidates)) == len(case.candidates)
            assert case.stake >= 0
        assert len({c.case_id for c in problem.cases}) == len(problem.cases)


def test_the_limits_are_really_used_across_the_default_set():
    cases = {len(p.cases) for p in PROBLEMS}
    flights = {len(p.flights) for p in PROBLEMS}
    assert {2, 6} <= cases and {1, 4} <= flights
    assert {0, 6} <= {f.free for p in PROBLEMS for f in p.flights}
    assert {1, 4} <= {c.passenger_count for p in PROBLEMS for c in p.cases}
    assert any(not c.candidates for p in PROBLEMS for c in p.cases)  # a case may have none
    assert len({c.stake for p in PROBLEMS for c in p.cases}) > 20  # random stakes


def test_every_problem_can_be_brute_forced():
    # The worst case by the limits: 6 cases that all list 4 flights = 5**6 ways, far below the limit.
    assert (4 + 1) ** 6 <= MAX_BRUTE_FORCE
    for problem in PROBLEMS:
        assert 0 <= optimal_coverage(problem) <= sum(c.passenger_count for c in problem.cases)


# ------------------------------------------------------------------------------------------------ the checker
def test_the_independent_checker_finds_an_overbooked_flight():
    problem = tiny(free=1, passengers=2)
    over = Allocation(cases=[CaseAllocation(case_id=1, options=[key(1)])])
    assert independent_check(problem, over) is True


def test_the_independent_checker_counts_every_option_of_a_flight():
    problem = AllocationProblem(
        flights=[FlightSeats(flight=key(1), free=3)],
        cases=[AllocationCase(case_id=1, passenger_count=2, candidates=[key(1)]),
               AllocationCase(case_id=2, passenger_count=2, candidates=[key(1)])],
    )
    two = Allocation(cases=[CaseAllocation(case_id=1, options=[key(1)]), CaseAllocation(case_id=2, options=[key(1)])])
    one = Allocation(cases=[CaseAllocation(case_id=1, options=[key(1)]), CaseAllocation(case_id=2, options=[])])
    assert independent_check(problem, two) is True and independent_check(problem, one) is False


def test_the_independent_checker_finds_a_flight_that_is_not_a_candidate():
    problem = tiny(free=5, candidates=(1,))
    other = Allocation(cases=[CaseAllocation(case_id=1, options=[key(2)])])  # key 2 has seats but is not a candidate
    assert independent_check(problem, other) is True


def test_the_independent_checker_finds_a_flight_the_problem_does_not_have():
    problem = tiny(free=5)
    ghost = Allocation(cases=[CaseAllocation(case_id=1, options=[key(99)])])
    assert independent_check(problem, ghost) is True


def test_the_independent_checker_accepts_a_good_allocation():
    problem = tiny(free=2, passengers=2)
    good = Allocation(cases=[CaseAllocation(case_id=1, options=[key(1)])])
    assert independent_check(problem, good) is False
    assert check_allocation(problem, good) == []


def test_the_independent_checker_is_independent_of_check_allocation():
    # Not a copy and not a wrapper: it does not call it, and it does not import it.
    import inspect

    source = inspect.getsource(independent_check)
    assert "check_allocation" not in source


def test_a_random_allocation_is_made_of_the_real_types_and_is_reproducible():
    import random

    problem = problem_at(3, 3)
    one = random_allocation(random.Random("a"), problem)
    assert isinstance(one, Allocation) and one == random_allocation(random.Random("a"), problem)
    assert all(len(entry.options) <= 2 for entry in one.cases)


def test_the_random_allocations_cover_every_kind_of_mistake():
    import random

    kinds = Counter()
    for i in range(200):
        problem = problem_at(DEFAULT_SEED, i)
        for k in range(RANDOM_ALLOCATIONS):
            for text in check_allocation(problem, random_allocation(random.Random(f"{DEFAULT_SEED}:{i}:{k}"), problem)):
                kinds[text.split(":")[0]] += 1
    for kind in ("over free seats", "not a candidate", "unknown flight", "same flight twice", "duplicate case",
                 "missing case", "left empty, seats were free"):
        assert kinds[kind] > 0, kind


# ------------------------------------------------------------------------------------------------ the run
def test_the_default_run_passes_and_prints_a_short_summary(capsys):
    code, out = run(["--random"], capsys)
    lines = out.out.splitlines()
    assert code == 0 and out.err == ""
    assert len(lines) < 25  # no row per problem
    text = out.out
    for part in ("200 problems", f"seed {DEFAULT_SEED}", "valid", "first_before_second", "stable",
                 "coverage_vs_optimal", "unexcused priority inversions", "checked 1000", "property violations"):
        assert part in text
    hard = [line for line in lines if line.startswith("HARD:")]
    assert len(hard) == 4 and all(line.endswith("PASS") for line in hard)


def test_the_summary_numbers_are_the_ones_of_the_real_functions(capsys):
    from app.allocation_choice import AllocationChoice
    from app.evals.scoring_allocation import score_allocation

    code, out = run(["--random", "--problems", "30", "--seed", "11"], capsys)
    scores = []
    for i in range(30):
        problem = problem_at(11, i)
        scores.append(score_allocation(problem, AllocationChoice(allocate(problem), "fallback", "unexpected")))
    mean = sum(s["coverage_vs_optimal"] for s in scores) / 30
    exact = sum(1 for s in scores if s["coverage_vs_optimal"] == 1.0)
    unexcused = sum(1 for s in scores if s["priority_inversions_unexcused"] > 0)
    assert f"mean {mean:.2f}" in out.out
    assert f"min {min(s['coverage_vs_optimal'] for s in scores):.2f}" in out.out
    assert f"exactly optimal {100 * exact / 30:.1f}% ({exact} of 30)" in out.out
    assert f"unexcused priority inversions   {unexcused} of 30 problems" in out.out


def test_the_counts_of_the_random_allocations_add_up(capsys):
    import random

    code, out = run(["--random", "--problems", "40", "--seed", "5"], capsys)
    accepted = rejected = 0
    kinds = Counter()
    for i in range(40):
        problem = problem_at(5, i)
        for k in range(5):
            texts = check_allocation(problem, random_allocation(random.Random(f"5:{i}:{k}"), problem))
            accepted += not texts
            rejected += bool(texts)
            kinds.update(t.split(":")[0] for t in texts)
    assert f"checked 200, accepted as valid {accepted}, rejected {rejected}" in out.out
    for kind, count in kinds.items():
        assert f"{kind}={count}" in out.out


def test_the_same_seed_gives_the_same_output_and_another_seed_a_different_one(capsys):
    _, one = run(["--random", "--seed", "3"], capsys)
    _, two = run(["--random", "--seed", "3"], capsys)
    _, other = run(["--random", "--seed", "4"], capsys)
    assert one.out == two.out
    assert one.out != other.out


def test_the_problems_option_sets_the_number(capsys):
    code, out = run(["--random", "--problems", "7"], capsys)
    assert code == 0 and "7 problems" in out.out and "checked 35" in out.out


# ------------------------------------------------------------------------------------------------ broken parts
def first_index_where(broken, seed=DEFAULT_SEED, count=DEFAULT_PROBLEMS):
    for i in range(count):
        problem = problem_at(seed, i)
        if check_allocation(problem, broken(problem)):
            return i
    return None


def overbooking_allocator(problem):
    """Gives every case its first candidate and ignores the seats."""
    return Allocation(cases=[
        CaseAllocation(case_id=c.case_id, options=c.candidates[:1]) for c in sorted(problem.cases, key=lambda c: c.case_id)
    ])


def test_a_broken_allocator_gives_exit_1_and_the_seed_and_index_of_the_problem(monkeypatch, capsys):
    monkeypatch.setattr(random_problems, "allocate", overbooking_allocator)
    expected = first_index_where(overbooking_allocator)
    assert expected is not None
    code, out = run(["--random"], capsys)
    assert code == 1
    assert f"FAIL: problem {expected} (seed {DEFAULT_SEED}): valid=0" in out.out
    assert "HARD: the fallback is always valid ... FAIL" in out.out


def test_the_printed_seed_and_index_reproduce_the_problem(monkeypatch, capsys):
    monkeypatch.setattr(random_problems, "allocate", overbooking_allocator)
    run(["--random", "--seed", "9"], capsys)
    code, out = run(["--random", "--seed", "9"], capsys)
    found = re.search(r"FAIL: problem (\d+) \(seed 9\)", out.out)
    assert found
    assert check_allocation(problem_at(9, int(found.group(1))), overbooking_allocator(problem_at(9, int(found.group(1)))))


def test_an_allocator_that_skips_second_choices_wrongly_fails_first_before_second(monkeypatch, capsys):
    def second_first(problem):
        # Every case with candidates takes its two best flights at once, so a later case can be left without one.
        remaining = {f.flight: f.free for f in problem.flights}
        entries = []
        for case in sorted(problem.cases, key=lambda c: c.case_id):
            taken = []
            for flight in case.candidates:
                if len(taken) < 2 and remaining[flight] >= case.passenger_count:
                    remaining[flight] -= case.passenger_count
                    taken.append(flight)
            entries.append(CaseAllocation(case_id=case.case_id, options=taken))
        return Allocation(cases=entries)

    monkeypatch.setattr(random_problems, "allocate", second_first)
    code, out = run(["--random"], capsys)
    assert code == 1 and "first_before_second=" in out.out and "HARD: the fallback has first choices before second ... FAIL" in out.out


def test_an_allocator_that_depends_on_the_order_of_the_cases_fails_stable(monkeypatch, capsys):
    def by_list_order(problem):
        return allocation_module._two_passes(problem, list(problem.cases))  # the order of the list, not of the stake

    monkeypatch.setattr(permutation_stable, "__defaults__", (by_list_order,))
    code, out = run(["--random"], capsys)
    assert code == 1 and re.search(r"FAIL: problem \d+ \(seed \d+\): stable=0", out.out)
    assert "HARD: the fallback is stable ... FAIL" in out.out


def test_a_checker_that_accepts_everything_makes_the_property_fail(monkeypatch, capsys):
    monkeypatch.setattr(random_problems, "check_allocation", lambda problem, allocation: [])
    code, out = run(["--random", "--problems", "50"], capsys)
    assert code == 1
    assert re.search(r"FAIL: allocation \d+ of problem \d+ \(seed \d+\): accepted but overbooked or not a candidate", out.out)
    assert "HARD: check_allocation never accepts an overbooked or non-candidate allocation ... FAIL" in out.out
    violations = re.search(r"property violations .* (\d+)", out.out)
    assert violations and int(violations.group(1)) > 0


def test_a_checker_that_rejects_everything_does_not_break_the_property(monkeypatch, capsys):
    # The property is one-way: it only forbids accepting a bad allocation. Rejecting a good one is not tested here.
    monkeypatch.setattr(random_problems, "check_allocation", lambda problem, allocation: ["unknown case: 0"])
    code, out = run(["--random", "--problems", "10"], capsys)
    assert "HARD: check_allocation never accepts an overbooked or non-candidate allocation ... PASS" in out.out


# ------------------------------------------------------------------------------------------------ options
@pytest.mark.parametrize("argv", [
    ["--random", "--problems", "0"], ["--random", "--problems", "abc"], ["--random", "--problems", "-1"],
    ["--random", "--problems", "100000"], ["--random", "--problems"], ["--random", "--seed"],
    ["--random", "--seed", "x"], ["--random", "--seed", "-3"], ["--random", "--problems", "5", "--problems", "6"],
    ["--random", "--bogus"], ["--random", "--langfuse"], ["--random", "--real"], ["--problems", "5"], ["--seed", "1"],
])
def test_a_bad_option_gives_exit_2_one_usage_line_and_no_run(argv, capsys):
    code = runner.main(argv)
    captured = capsys.readouterr()
    assert code == 2 and captured.out == ""
    assert "usage" in captured.err.lower() and "--random" in captured.err


# ------------------------------------------------------------------------------------------------ the other modes
def test_the_offline_run_is_unchanged(capsys):
    assert runner.main([]) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith("23 scenarios: 23 passed, 0 failed")


def test_real_is_still_routed_to_the_real_mode_and_random_is_not(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(real_run, "main_real", lambda argv, **kw: seen.append(argv) or 0)
    assert runner.main(["--real", "--runs", "2"]) == 0 and seen == [["--real", "--runs", "2"]]
    monkeypatch.setattr(random_problems, "main_random", lambda argv: seen.append(argv) or 0)
    assert runner.main(["--random", "--seed", "2"]) == 0 and seen[-1] == ["--random", "--seed", "2"]


def test_the_random_run_loads_no_settings_and_builds_no_client_and_sends_nothing(monkeypatch, capsys):
    def boom(*args, **kwargs):
        raise AssertionError("it must not be used")

    monkeypatch.setattr(runner, "load_settings", boom)
    monkeypatch.setattr(runner, "make_client", boom)
    monkeypatch.setattr(real_run, "get_llm_client", boom)
    import boto3

    monkeypatch.setattr(boto3, "Session", boom)
    assert runner.main(["--random", "--problems", "10"]) == 0


# ------------------------------------------------------------------------------------------------ privacy
def test_the_output_holds_only_numbers_and_our_own_words(capsys):
    code, out = run(["--random"], capsys)
    text = out.out + out.err
    for forbidden in ("@", "http", "arn:", "SECRET", "token", "password", "BEGIN"):
        assert forbidden not in text
    assert not re.search(r"\b\d{12}\b", text)  # no account number
    # a violation kind is a fixed prefix of check_allocation, never a flight or a case id
    assert not re.search(r"\bT\d|R\d|flight [0-9A-Z]{3,}", text.replace("flight", "flight "))
