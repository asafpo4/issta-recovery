"""Tests of the allocation (4.6): allocate, check_allocation and build_problem. Pure code, no network."""

from datetime import datetime, timedelta, timezone
from itertools import permutations

import pytest
from pydantic import ValidationError

from app.allocation import (
    Allocation,
    AllocationCase,
    AllocationProblem,
    CaseAllocation,
    FlightKey,
    FlightSeats,
    allocate,
    build_problem,
    check_allocation,
)
from app.candidates import find_candidates
from app.jobs import CaseInfo
from app.ranking import rank_candidates
from app.rules.amounts import load_amounts
from app.rules.cancellation import cancellation_amounts
from helpers import cancelled_flight, seat_block

UTC = timezone.utc
BASE = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


# Small helpers: flights are named by one letter. All of them are D flights at the same time.
def fk(name: str) -> FlightKey:
    return FlightKey(flight_number=name, direction="D", scheduled_time=BASE)


def make_problem(seats: dict, cases: list) -> AllocationProblem:
    # seats: {"A": 5}; cases: [(case_id, passenger_count, ["A", "B"]), ...] with candidates best first.
    return AllocationProblem(
        flights=[FlightSeats(flight=fk(name), free=free) for name, free in seats.items()],
        cases=[AllocationCase(case_id=cid, passenger_count=pc, candidates=[fk(n) for n in names])
               for cid, pc, names in cases],
    )


def make_allocation(entries) -> Allocation:
    # entries: {1: ["A", "B"], 2: []} or a list of (case_id, [names]) pairs (a list can repeat a case id).
    pairs = entries.items() if isinstance(entries, dict) else entries
    return Allocation(cases=[CaseAllocation(case_id=cid, options=[fk(n) for n in names]) for cid, names in pairs])


def as_names(allocation: Allocation) -> dict:
    return {c.case_id: [o.flight_number for o in c.options] for c in allocation.cases}


def run(problem: AllocationProblem) -> dict:
    # allocate, and every allocate test also checks that check_allocation accepts the output.
    allocation = allocate(problem)
    assert check_allocation(problem, allocation) == []
    return as_names(allocation)


# ---------------------------------------------------------------- allocate: the table
ALLOCATE_TABLE = [
    pytest.param(
        {"A": 0, "B": 0},
        [(1, 1, ["A", "B"]), (2, 2, ["A"])],
        {1: [], 2: []},
        id="no seats at all",
    ),
    pytest.param(
        {"A": 1},
        [(1, 1, ["A"]), (2, 1, ["A"])],
        {1: ["A"], 2: []},
        id="one seat, two cases of the same size: the lower case id wins",
    ),
    pytest.param(
        {"A": 2},
        [(1, 1, ["A"]), (2, 2, ["A"])],
        {1: [], 2: ["A"]},
        id="one seat pair: the larger booking goes first",
    ),
    pytest.param(
        {"A": 3, "B": 3},
        [(1, 5, ["A", "B"]), (2, 2, ["A", "B"])],
        {1: [], 2: ["A", "B"]},
        id="a big booking that fits nowhere gets nothing, the others still get seats",
    ),
    pytest.param(
        {"A": 2, "B": 1},
        [(1, 2, ["A", "B"]), (2, 2, ["A", "B"]), (3, 1, ["A", "B"])],
        {1: ["A"], 2: [], 3: ["B"]},
        id="two cases compete for the last seats",
    ),
    pytest.param(
        {"A": 1, "B": 1},
        [(1, 1, ["A", "B"]), (2, 1, ["A", "B"])],
        {1: ["A"], 2: ["B"]},
        id="everyone gets a first option before anyone gets a second",
    ),
    pytest.param(
        {"A": 2, "B": 1},
        [(1, 1, ["A", "B"]), (2, 1, ["B", "A"])],
        {1: ["A"], 2: ["B", "A"]},
        id="a second option uses the seats left after all the first options",
    ),
    pytest.param(
        {"A": 5, "B": 5, "C": 5},
        [(1, 2, ["A", "B", "C"])],
        {1: ["A", "B"]},
        id="two options are on two different flights, best ranked first",
    ),
    pytest.param(
        {"A": 5, "B": 1, "C": 5},
        [(1, 2, ["A", "B", "C"])],
        {1: ["A", "C"]},
        id="the second option skips a flight with too few seats",
    ),
    pytest.param(
        {"A": 5},
        [(1, 2, ["A"])],
        {1: ["A"]},
        id="one candidate: one option only, never the same flight twice",
    ),
    pytest.param(
        {"A": 4},
        [(1, 4, ["A"])],
        {1: ["A"]},
        id="exactly the free seats fits",
    ),
    pytest.param({}, [], {}, id="no cases at all"),
]


@pytest.mark.parametrize("seats,cases,expected", ALLOCATE_TABLE)
def test_allocate_table(seats, cases, expected):
    assert run(make_problem(seats, cases)) == expected


def test_no_flight_gets_more_passengers_than_its_free_seats():
    seats = {"A": 3, "B": 4, "C": 2}
    cases = [(1, 2, ["A", "B", "C"]), (2, 3, ["A", "B"]), (3, 2, ["B", "C"]), (4, 1, ["A", "C"]), (5, 2, ["C", "A"])]
    problem = make_problem(seats, cases)
    allocation = allocate(problem)
    passengers = {cid: pc for cid, pc, _ in cases}
    used = {}
    for case in allocation.cases:
        for option in case.options:
            used[option.flight_number] = used.get(option.flight_number, 0) + passengers[case.case_id]
    assert all(used[name] <= seats[name] for name in used)


def test_output_lists_every_case_sorted_by_case_id():
    problem = make_problem({"A": 0}, [(9, 1, ["A"]), (2, 1, ["A"]), (5, 1, ["A"])])
    assert [c.case_id for c in allocate(problem).cases] == [2, 5, 9]


def test_same_input_in_any_order_gives_the_same_output():
    seats = {"A": 3, "B": 2, "C": 4}
    cases = [(1, 2, ["A", "B"]), (2, 3, ["A", "C"]), (3, 2, ["B", "C"]), (4, 1, ["C", "A"])]
    expected = allocate(make_problem(seats, cases))
    for arrangement in permutations(cases):
        assert allocate(make_problem(seats, list(arrangement))) == expected
    reversed_seats = dict(reversed(list(seats.items())))
    assert allocate(make_problem(reversed_seats, cases)) == expected


def test_allocate_does_not_change_its_input():
    problem = make_problem({"A": 3, "B": 3}, [(1, 2, ["A", "B"]), (2, 2, ["A", "B"])])
    before = problem.model_dump()
    allocate(problem)
    assert problem.model_dump() == before


def test_the_output_is_plain_data_and_survives_json():
    # PR 6: a model's answer is parsed into the same shape, so a JSON round trip must give the same value.
    problem = make_problem({"A": 3, "B": 3}, [(1, 2, ["A", "B"]), (2, 2, ["A"])])
    allocation = allocate(problem)
    assert Allocation.model_validate_json(allocation.model_dump_json()) == allocation


# ---------------------------------------------------------------- the problem is validated
def flights(*pairs):
    return [FlightSeats(flight=fk(n), free=f) for n, f in pairs]


def case(cid, pc, names):
    return AllocationCase(case_id=cid, passenger_count=pc, candidates=[fk(n) for n in names])


BAD_PROBLEMS = [
    pytest.param(lambda: AllocationProblem(flights=flights(("A", 1)), cases=[case(1, 1, ["A"]), case(1, 1, ["A"])]),
                 id="duplicate case id"),
    pytest.param(lambda: AllocationProblem(flights=flights(("A", 1), ("A", 2)), cases=[case(1, 1, ["A"])]),
                 id="duplicate flight"),
    pytest.param(lambda: AllocationProblem(flights=flights(("A", 1)), cases=[case(1, 1, ["B"])]),
                 id="a candidate that is not in the flights"),
    pytest.param(lambda: AllocationProblem(flights=flights(("A", 1)), cases=[case(1, 1, ["A", "A"])]),
                 id="a candidate repeated in one case"),
    pytest.param(lambda: AllocationProblem(flights=flights(("A", -1)), cases=[case(1, 1, ["A"])]),
                 id="free seats below 0"),
    pytest.param(lambda: AllocationProblem(flights=flights(("A", 1)), cases=[case(1, 0, ["A"])]),
                 id="passenger count 0"),
]


@pytest.mark.parametrize("build", BAD_PROBLEMS)
def test_a_bad_problem_is_refused(build):
    with pytest.raises(ValidationError):
        build()


def test_a_flight_key_with_a_naive_time_is_refused():
    with pytest.raises(ValidationError):
        FlightKey(flight_number="A", direction="D", scheduled_time=datetime(2026, 12, 8, 12, 0))


# ---------------------------------------------------------------- check_allocation: each broken allocation
# Each row breaks exactly one rule and must give exactly one violation text, with the expected start.
GOOD = {"A": 5, "B": 5}
BROKEN = [
    pytest.param(GOOD, [(1, 1, ["A", "B"])], {1: ["A"], 99: ["A"]}, "unknown case", id="1 unknown case"),
    pytest.param(GOOD, [(1, 1, ["A"]), (2, 1, ["A"])], {1: ["A"]}, "missing case", id="2 missing case"),
    pytest.param(GOOD, [(1, 1, ["A"])], [(1, ["A"]), (1, ["A"])], "duplicate case", id="3 duplicate case"),
    pytest.param(GOOD, [(1, 1, ["A"])], {1: ["Z"]}, "unknown flight", id="4 unknown flight"),
    pytest.param(GOOD, [(1, 1, ["A"])], {1: ["B"]}, "not a candidate", id="5 not a candidate of this case"),
    pytest.param({"A": 5, "B": 5, "C": 5}, [(1, 1, ["A", "B", "C"])], {1: ["A", "B", "C"]},
                 "too many options", id="6 three options"),
    pytest.param(GOOD, [(1, 1, ["A"])], {1: ["A", "A"]}, "same flight twice", id="7 same flight twice"),
    pytest.param({"A": 1}, [(1, 1, ["A"]), (2, 1, ["A"])], {1: ["A"], 2: ["A"]},
                 "over free seats", id="8 flight over its free seats"),
    pytest.param({"A": 2}, [(1, 1, ["A"])], {1: []},
                 "left empty, seats were free", id="9 empty case, seats were free"),
    pytest.param({"A": 1, "B": 1}, [(1, 1, ["A", "B"]), (2, 1, ["B"])], {1: ["A", "B"], 2: []},
                 "left empty, seats used by a second option", id="10 empty case, a second option took the seat"),
]


@pytest.mark.parametrize("seats,cases,allocation,start", BROKEN)
def test_check_rejects_each_broken_allocation(seats, cases, allocation, start):
    violations = check_allocation(make_problem(seats, cases), make_allocation(allocation))
    assert len(violations) == 1
    assert violations[0].startswith(start)


def test_check_accepts_a_valid_allocation_with_fewer_than_two_options():
    # Spec line 77: "up to 2". One option where two would fit is allowed.
    problem = make_problem({"A": 5, "B": 5}, [(1, 1, ["A", "B"])])
    assert check_allocation(problem, make_allocation({1: ["B"]})) == []


def test_check_accepts_a_worse_ranked_choice():
    # Spec line 62: the model may choose; the rank order is not checked.
    problem = make_problem({"A": 5, "B": 5}, [(1, 1, ["A", "B"])])
    assert check_allocation(problem, make_allocation({1: ["B", "A"]})) == []


def test_check_gives_several_violations_in_a_stable_order():
    problem = make_problem({"A": 1}, [(1, 1, ["A"]), (2, 1, ["A"]), (3, 1, ["A"])])
    allocation = make_allocation({1: ["A"], 2: ["A"], 77: []})
    violations = check_allocation(problem, allocation)
    assert [v.split(":")[0] for v in violations] == ["unknown case", "missing case", "over free seats"]
    assert violations == check_allocation(problem, allocation)


def test_check_on_an_empty_problem_is_valid():
    assert check_allocation(make_problem({}, []), Allocation(cases=[])) == []


def test_an_unknown_flight_does_not_crash_the_seat_check():
    problem = make_problem({"A": 1}, [(1, 1, ["A"])])
    violations = check_allocation(problem, make_allocation({1: ["A", "Z", "Z"]}))
    assert any(v.startswith("unknown flight") for v in violations)


# ---------------------------------------------------------------- build_problem
def ranked_for(blocks, passengers=1):
    cancelled = cancelled_flight()
    amounts = cancellation_amounts(passengers, 1, BASE - timedelta(days=3), BASE, load_amounts())
    return rank_candidates(cancelled, blocks, amounts)


def case_info(cid, pc):
    return CaseInfo(case_id=cid, status="OPEN", booking_id=cid * 10, passenger_count=pc,
                    package_price="100.00", leg="outbound")


def test_build_problem_takes_free_seats_and_keeps_the_rank_order():
    b1 = seat_block(when=BASE + timedelta(hours=1), number="6H201", free=7)
    b2 = seat_block(when=BASE + timedelta(hours=3), number="6H202", free=9)
    ranked = ranked_for([b2, b1])
    problem = build_problem([case_info(1, 2), case_info(2, 3)], {1: ranked, 2: ranked})
    assert {f.flight.flight_number: f.free for f in problem.flights} == {"6H201": 7, "6H202": 9}
    assert [c.flight_number for c in problem.cases[0].candidates] == [r.block.flight_number for r in ranked]
    assert [(c.case_id, c.passenger_count) for c in problem.cases] == [(1, 2), (2, 3)]


def test_build_problem_refuses_two_different_free_counts_for_one_flight():
    one = seat_block(when=BASE + timedelta(hours=1), number="6H201", free=7)
    other = seat_block(when=BASE + timedelta(hours=1), number="6H201", free=6)
    with pytest.raises(ValueError):
        build_problem([case_info(1, 1), case_info(2, 1)], {1: ranked_for([one]), 2: ranked_for([other])})


def test_build_problem_gives_an_empty_candidate_list_to_a_case_with_no_candidates():
    problem = build_problem([case_info(1, 1)], {1: []})
    assert problem.cases[0].candidates == []
    assert allocate(problem).cases[0].options == []


# ---------------------------------------------------------------- REAL NUMBERS: flight 565 on 2026-12-03
# Cancelled: 565 D, ATH, 2026-12-03 16:20Z. Candidates in rank order: 569, 563, 561, 565 (14 free seats each).
REAL_CANCELLED = cancelled_flight(
    when=datetime(2026, 12, 3, 16, 20, tzinfo=UTC), number="565", direction="D", airport="ATH"
)
REAL_BLOCKS = [
    seat_block(when=datetime(2026, 12, 3, 8, 10, tzinfo=UTC), number="563", free=14, sold=6),
    seat_block(when=datetime(2026, 12, 3, 15, 45, tzinfo=UTC), number="569", free=14, sold=6),
    seat_block(when=datetime(2026, 12, 4, 7, 0, tzinfo=UTC), number="561", free=14, sold=6),
    seat_block(when=datetime(2026, 12, 4, 13, 25, tzinfo=UTC), number="565", free=14, sold=6),
]
REAL_NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
# (case_id, passengers): 36 passengers, 10 cases. Two options each would need up to 72 seats; there are 56.
REAL_CASES = [(1, 2), (2, 6), (3, 4), (4, 1), (5, 5), (6, 3), (7, 6), (8, 2), (9, 4), (10, 3)]
# Expected result. Order of work: 6 passengers (cases 2, 7), 5 (case 5), 4 (3, 9), 3 (6, 10), 2 (1, 8), 1 (4).
REAL_EXPECTED = {
    1: ["569"],
    2: ["569", "561"],
    3: ["563"],
    4: ["563"],
    5: ["563", "565"],
    6: ["561", "565"],
    7: ["569", "565"],
    8: ["561"],
    9: ["563"],
    10: ["561"],
}


def real_problem():
    amounts_table = load_amounts()
    cases, ranked = [], {}
    for cid, passengers in REAL_CASES:
        cases.append(case_info(cid, passengers))
        amounts = cancellation_amounts(
            passengers, 1, REAL_CANCELLED.scheduled_time - timedelta(days=3), REAL_CANCELLED.scheduled_time,
            amounts_table,
        )
        candidates = find_candidates(REAL_CANCELLED, passengers, REAL_BLOCKS, REAL_NOW)
        ranked[cid] = rank_candidates(REAL_CANCELLED, candidates, amounts)
    return build_problem(cases, ranked)


def test_real_numbers_flight_565():
    problem = real_problem()
    assert [f.flight_number for f in problem.cases[0].candidates] == ["569", "563", "561", "565"]
    assert run(problem) == REAL_EXPECTED


def test_real_numbers_seats_left_per_flight():
    allocation = allocate(real_problem())
    passengers = dict(REAL_CASES)
    left = {"569": 14, "563": 14, "561": 14, "565": 14}
    for c in allocation.cases:
        for option in c.options:
            left[option.flight_number] -= passengers[c.case_id]
    assert left == {"569": 0, "563": 0, "561": 0, "565": 0}


def test_real_numbers_in_any_input_order():
    expected = allocate(real_problem())
    problem = real_problem()
    shuffled = AllocationProblem(flights=list(reversed(problem.flights)), cases=list(reversed(problem.cases)))
    assert allocate(shuffled) == expected
