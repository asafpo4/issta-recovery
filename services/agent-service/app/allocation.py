"""Allocation of the alternative flights to the cases of ONE cancelled flight. Pure code: no network,
no database, no clock, no model.

The input and the output are plain data (FlightKey, case id, numbers), so that in PR 6 a model's answer
can be parsed into the same shape. Two separate parts:
  allocate          the deterministic allocation (and the fallback when the model fails, spec line 92);
  check_allocation  a validator that can check ANY allocation, ours or a model's.

The order of the bookings: the highest stake first (priority.py: who loses the most money without its best
flight). If that order serves fewer passengers than "larger booking first", the larger-first order is used.

Rules (spec lines 11, 62, 77): a booking is never split, up to 2 alternatives per case on 2 different
flights, both are held (so both use seats), and everyone gets a first option before anyone gets a second.
Only OPEN cases come in. CONTACT cases are skipped by the caller.

Not here: holds (4.7), saving the plan (PR 10).
"""

from collections import Counter
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.jobs import CaseInfo, UtcDateTime
from app.ranking import RankedCandidate

MAX_OPTIONS = 2  # spec line 77: "Up to 2 held alternatives"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FlightKey(_Strict):
    """A flight is its number, direction and scheduled time, never the number alone."""

    flight_number: str
    direction: Literal["D", "A"]
    scheduled_time: UtcDateTime


class FlightSeats(_Strict):
    flight: FlightKey
    free: Annotated[int, Field(ge=0)]


class AllocationCase(_Strict):
    case_id: int
    passenger_count: Annotated[int, Field(ge=1)]
    candidates: list[FlightKey]  # best first (cheapest, then the legal ranking), never cut
    stake: Decimal = Decimal(0)  # how much more it costs without its best flight


class AllocationProblem(_Strict):
    flights: list[FlightSeats]
    cases: list[AllocationCase]

    @model_validator(mode="after")
    def _check_shape(self):
        seats = [f.flight for f in self.flights]
        if len(set(seats)) != len(seats):
            raise ValueError("a flight is listed twice")
        case_ids = [c.case_id for c in self.cases]
        if len(set(case_ids)) != len(case_ids):
            raise ValueError("a case id is listed twice")
        known = set(seats)
        for case in self.cases:
            if len(set(case.candidates)) != len(case.candidates):
                raise ValueError("a candidate is repeated in one case")
            if not set(case.candidates) <= known:
                raise ValueError("a candidate is not in the flights")
        return self


class CaseAllocation(_Strict):
    case_id: int
    options: list[FlightKey]  # 0, 1 or 2 flights, first option first
    # The case's place in the priority order (1 = first), saved with the plan so the holds use the same order,
    # also on a retry. 0 for every case: the order is "larger booking first".
    turn: int = 0


class Allocation(_Strict):
    cases: list[CaseAllocation]  # every case of the input, sorted by case id


def order_cases(cases: list) -> list:
    # Spec line 92: "By rank, larger booking first, then number".
    # Candidates keep their rank order; cases go by passenger count (large to small), then case id.
    # Public because the hold step (holding.py) must use the same order. Any object with
    # passenger_count and case_id works (AllocationCase, CaseInfo).
    return sorted(cases, key=lambda c: (-c.passenger_count, c.case_id))


def priority_order(cases: list[AllocationCase]) -> list[AllocationCase]:
    return sorted(cases, key=lambda c: (-c.stake, -c.passenger_count, c.case_id))


def covered_passengers(allocation: Allocation, problem: AllocationProblem) -> int:
    """The passengers of the cases that have at least one option: what the allocation actually serves."""
    passengers = {case.case_id: case.passenger_count for case in problem.cases}
    return sum(passengers[entry.case_id] for entry in allocation.cases if entry.options)


def _first_that_fits(case: AllocationCase, remaining: dict, skip: FlightKey | None) -> FlightKey | None:
    for flight in case.candidates:
        if flight != skip and remaining[flight] >= case.passenger_count:
            return flight
    return None


def _second_pass(ordered: list[AllocationCase], options: dict, remaining: dict) -> None:
    """Every case with ONE option, in order, takes its best other candidate that still has enough seats.
    Changes options and remaining."""
    for case in ordered:
        if len(options[case.case_id]) != 1:
            continue  # no first option means no second option; two options are already enough
        flight = _first_that_fits(case, remaining, skip=options[case.case_id][0])
        if flight is not None:
            remaining[flight] -= case.passenger_count
            options[case.case_id].append(flight)


def fill_second_choices(problem: AllocationProblem, allocation: Allocation) -> Allocation:
    """A VALID allocation (one that passed check_allocation) with its missing second choices added.
    What it already has is not changed, and its seats are taken before any is added."""
    passengers = {c.case_id: c.passenger_count for c in problem.cases}
    options = {e.case_id: list(e.options) for e in allocation.cases}
    remaining = {f.flight: f.free for f in problem.flights}
    for case_id, flights in options.items():
        for flight in flights:
            remaining[flight] -= passengers[case_id]
    # The order of allocate(): by turn, or larger booking first when every turn is 0.
    turns = {e.case_id: e.turn for e in allocation.cases}
    ordered = sorted(order_cases(problem.cases), key=lambda c: turns[c.case_id])
    _second_pass(ordered, options, remaining)
    return Allocation(cases=[e.model_copy(update={"options": options[e.case_id]}) for e in allocation.cases])


def _two_passes(problem: AllocationProblem, ordered: list[AllocationCase]) -> Allocation:
    """Pass 1: every case, in order, takes its best candidate that still has enough seats.
    Pass 2: the same, for a second option on a different flight. All of pass 1 comes before pass 2."""
    remaining = {f.flight: f.free for f in problem.flights}  # a copy: the problem is not changed
    options: dict[int, list[FlightKey]] = {c.case_id: [] for c in problem.cases}

    for case in ordered:  # pass 1
        flight = _first_that_fits(case, remaining, skip=None)
        if flight is not None:
            remaining[flight] -= case.passenger_count
            options[case.case_id].append(flight)

    _second_pass(ordered, options, remaining)

    by_size = order_cases(problem.cases)
    turns = {c.case_id: turn for turn, c in enumerate(ordered, start=1)} if ordered != by_size else {}
    return Allocation(cases=[
        CaseAllocation(case_id=cid, options=options[cid], turn=turns.get(cid, 0)) for cid in sorted(options)
    ])


def allocate(problem: AllocationProblem) -> Allocation:
    """Two passes in priority order, unless that serves fewer passengers than larger-first."""
    by_priority = _two_passes(problem, priority_order(problem.cases))
    by_size = _two_passes(problem, order_cases(problem.cases))
    if covered_passengers(by_priority, problem) < covered_passengers(by_size, problem):
        return by_size
    return by_priority


def flight_text(flight: FlightKey) -> str:
    return f"{flight.flight_number} {flight.direction} {flight.scheduled_time:%Y-%m-%dT%H:%MZ}"


def _flight_order(flight: FlightKey):
    return (flight.flight_number, flight.direction, flight.scheduled_time)


def check_allocation(problem: AllocationProblem, allocation: Allocation) -> list[str]:
    """A list of violation texts, empty when the allocation is valid. Texts hold only ids and flights.

    The order of the texts is fixed: checks on the list of cases (1 to 3), then per case by case id
    (4 to 7), then per flight (8), then per empty case by case id (9 and 10).
    An unknown case or flight is reported once and then left out of the other checks.
    """
    free = {f.flight: f.free for f in problem.flights}
    known = {c.case_id: c for c in problem.cases}
    violations: list[str] = []

    # Checks 1, 2, 3: which cases are in the allocation. Of a duplicate, the first one is used.
    chosen: dict[int, list[FlightKey]] = {}
    for entry in allocation.cases:
        if entry.case_id not in known:
            violations.append(f"unknown case: {entry.case_id}")
        elif entry.case_id in chosen:
            violations.append(f"duplicate case: {entry.case_id}")
        else:
            chosen[entry.case_id] = entry.options
    for case_id in sorted(known):
        if case_id not in chosen:
            violations.append(f"missing case: {case_id}")

    # Checks 4 to 7: the options of each case.
    for case_id in sorted(chosen):
        options = chosen[case_id]
        candidates = set(known[case_id].candidates)
        for flight in dict.fromkeys(options):  # each flight once, in order
            if flight not in free:
                violations.append(f"unknown flight: case {case_id} has flight {flight_text(flight)}")
            elif flight not in candidates:
                violations.append(f"not a candidate: case {case_id} has flight {flight_text(flight)}")
        if len(options) > MAX_OPTIONS:
            violations.append(f"too many options: case {case_id} has {len(options)}")
        if len(set(options)) < len(options):
            violations.append(f"same flight twice: case {case_id}")

    # Check 8: passengers per flight over ALL options (both options hold seats).
    # used_first counts the first options only, for check 10.
    used_all: Counter = Counter()
    used_first: Counter = Counter()
    for case_id, options in chosen.items():
        passengers = known[case_id].passenger_count
        for position, flight in enumerate(options):
            if flight in free:
                used_all[flight] += passengers
                if position == 0:
                    used_first[flight] += passengers
    for flight in sorted(used_all, key=_flight_order):
        if used_all[flight] > free[flight]:
            violations.append(f"over free seats: flight {flight_text(flight)}")

    # Checks 9 and 10: "could have had a first option". A case with no option, and a candidate of its
    # own that still fits (9) in the seats left after all the options, or (10) in the seats left after
    # the first options only (so a second option took the seats).
    for case_id in sorted(chosen):
        if chosen[case_id]:
            continue
        case = known[case_id]
        if any(free[f] - used_all[f] >= case.passenger_count for f in case.candidates):
            violations.append(f"left empty, seats were free: case {case_id}")
        elif any(free[f] - used_first[f] >= case.passenger_count for f in case.candidates):
            violations.append(f"left empty, seats used by a second option: case {case_id}")

    return violations


def _key(candidate: RankedCandidate) -> FlightKey:
    block = candidate.block
    return FlightKey(flight_number=block.flight_number, direction=block.direction, scheduled_time=block.scheduled_time)


def build_problem(
    cases: list[CaseInfo], ranked: dict[int, list[RankedCandidate]], stakes: dict[int, Decimal] | None = None
) -> AllocationProblem:
    """The plain input from the job's OPEN cases and the ranked candidates of each (by case id).
    The caller skips CONTACT cases. A flight must have the same free seats everywhere, else ValueError."""
    free: dict[FlightKey, int] = {}
    allocation_cases = []
    for case in cases:
        candidates = []
        for candidate in ranked[case.case_id]:
            key = _key(candidate)
            if free.setdefault(key, candidate.block.free) != candidate.block.free:
                raise ValueError("one flight has two different free seat counts")
            candidates.append(key)
        allocation_cases.append(
            AllocationCase(case_id=case.case_id, passenger_count=case.passenger_count, candidates=candidates,
                           stake=(stakes or {}).get(case.case_id, Decimal(0)))
        )
    return AllocationProblem(
        flights=[FlightSeats(flight=key, free=seats) for key, seats in free.items()], cases=allocation_cases
    )
