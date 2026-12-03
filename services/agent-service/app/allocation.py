"""Allocation of the alternative flights to the cases of ONE cancelled flight. Pure code: no network,
no database, no clock, no model.

The input and the output are plain data (FlightKey, case id, numbers), so that in PR 6 a model's answer
can be parsed into the same shape. Two separate parts:
  allocate          the deterministic allocation (and the fallback when the model fails, spec line 92);
  check_allocation  a validator that can check ANY allocation, ours or a model's.

Rules (spec lines 11, 62, 77): a booking is never split, up to 2 alternatives per case on 2 different
flights, both are held (so both use seats), and everyone gets a first option before anyone gets a second.
Only OPEN cases come in. CONTACT cases are skipped by the caller.

Not here: holds (4.7), saving the plan (PR 10).
"""

from collections import Counter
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
    candidates: list[FlightKey]  # best first (the output of rank_candidates), never cut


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


class Allocation(_Strict):
    cases: list[CaseAllocation]  # every case of the input, sorted by case id


def order_cases(cases: list) -> list:
    # Spec line 92: "By rank, larger booking first, then number".
    # Candidates keep their rank order; cases go by passenger count (large to small), then case id.
    # Public because the hold step (holding.py) must use the same order. Any object with
    # passenger_count and case_id works (AllocationCase, CaseInfo).
    return sorted(cases, key=lambda c: (-c.passenger_count, c.case_id))


def _first_that_fits(case: AllocationCase, remaining: dict, skip: FlightKey | None) -> FlightKey | None:
    for flight in case.candidates:
        if flight != skip and remaining[flight] >= case.passenger_count:
            return flight
    return None


def allocate(problem: AllocationProblem) -> Allocation:
    """Pass 1: every case, in order, takes its best candidate that still has enough seats.
    Pass 2: the same, for a second option on a different flight. All of pass 1 comes before pass 2."""
    remaining = {f.flight: f.free for f in problem.flights}  # a copy: the problem is not changed
    options: dict[int, list[FlightKey]] = {c.case_id: [] for c in problem.cases}
    ordered = order_cases(problem.cases)

    for case in ordered:  # pass 1
        flight = _first_that_fits(case, remaining, skip=None)
        if flight is not None:
            remaining[flight] -= case.passenger_count
            options[case.case_id].append(flight)

    for case in ordered:  # pass 2
        if not options[case.case_id]:
            continue  # no first option means no second option
        flight = _first_that_fits(case, remaining, skip=options[case.case_id][0])
        if flight is not None:
            remaining[flight] -= case.passenger_count
            options[case.case_id].append(flight)

    return Allocation(cases=[CaseAllocation(case_id=cid, options=options[cid]) for cid in sorted(options)])


def _flight_text(flight: FlightKey) -> str:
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
                violations.append(f"unknown flight: case {case_id} has flight {_flight_text(flight)}")
            elif flight not in candidates:
                violations.append(f"not a candidate: case {case_id} has flight {_flight_text(flight)}")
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
            violations.append(f"over free seats: flight {_flight_text(flight)}")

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


def build_problem(cases: list[CaseInfo], ranked: dict[int, list[RankedCandidate]]) -> AllocationProblem:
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
            AllocationCase(case_id=case.case_id, passenger_count=case.passenger_count, candidates=candidates)
        )
    return AllocationProblem(
        flights=[FlightSeats(flight=key, free=seats) for key, seats in free.items()], cases=allocation_cases
    )
