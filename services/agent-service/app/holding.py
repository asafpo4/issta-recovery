"""Hold the seats of an Allocation in suppliers-sim, in two passes, with a fallback on a conflict.

Spec line 33: "a hold ends after 24h, 3h before the alternative departs ... whichever is first".
Spec line 94: "Hold conflict: Next candidate, plan updated; if none: refund plus contact email".
Spec line 77: "Up to 2 held alternatives". Spec line 62: "all get a first option before any gets a second".

Holds are made in the order of the plan (CaseAllocation.turn, else passenger count large to small, then case
id): pass 1 holds
the planned FIRST option of every case, pass 2 the planned SECOND option of every case.

A conflict (the hold function answers None, a 409) takes the NEXT candidate of the same case: the next
one in the case's own ranked list AFTER the flight that failed, skipping a flight already held for the
case and the planned flight of the case's other option. The list is never walked from the top and
nothing is allocated again. A case that runs out of candidates simply has that option missing. The database
constraint in suppliers-sim keeps the seats safe, so a fallback hold may take seats that a later case
planned: that case then falls back too.

A SupplierError (from the hold function) is not caught: the job fails and the queue delivers it again.
Holds already made stay held (nothing is released here). Not here: saving the plan (job_graph.py), offers (4.8).
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.allocation import MAX_OPTIONS, Allocation, FlightKey, order_cases
from app.jobs import CaseInfo
from app.ranking import RankedCandidate
from app.rules.cancellation import check_utc
from app.suppliers import Hold, SeatBlock

HOLD_MAX_LIFETIME = timedelta(hours=24)  # spec line 33: "a hold ends after 24h"
BEFORE_DEPARTURE_MARGIN = timedelta(hours=3)  # spec line 33: "3h before the alternative departs"
BEFORE_DELAYED_FLIGHT_MARGIN = timedelta(hours=1)  # spec section 3: "1h before the delayed flight"

# The call that holds seats: (case id as text, block, passengers, expires_at) -> Hold, or None for a 409.
# In production it is app.suppliers.hold_seats with the client fixed (functools.partial).
HoldFn = Callable[[str, SeatBlock, int, datetime], Hold | None]


def hold_expiry(now: datetime, departure: datetime, new_time: datetime | None = None) -> datetime:
    """The earliest of "now + 24h", "departure - 3h" and, for a delayed flight, "new_time - 1h". No clamping: a departure less than 3h away gives
    a time before now (the 4.4 filter keeps candidates 4h or more away). Both times must be UTC."""
    check_utc(now, "now")
    check_utc(departure, "departure")
    expiry = min(now + HOLD_MAX_LIFETIME, departure - BEFORE_DEPARTURE_MARGIN)
    if new_time is None:
        return expiry
    check_utc(new_time, "new_time")
    return min(expiry, new_time - BEFORE_DELAYED_FLIGHT_MARGIN)


def delayed_flight_expiry(now: datetime, departure: datetime) -> datetime:
    """The hold of the traveler's own delayed flight: the earlier of now + 24h and 1h before it leaves. The usual
    3h margin would lose a flight that leaves soon."""
    return min(now + HOLD_MAX_LIFETIME, departure - BEFORE_DELAYED_FLIGHT_MARGIN)


@dataclass(frozen=True)
class HeldOption:
    candidate: RankedCandidate  # the flight, its compensation amount, exempt, shift
    hold_id: int
    expires_at: datetime  # taken from the answer of suppliers-sim, not from our own clock


@dataclass(frozen=True)
class CaseHolds:
    case_id: int
    options: tuple[HeldOption, ...]  # 0, 1 or 2; the one held first comes first


@dataclass(frozen=True)
class HoldResult:
    cases: tuple[CaseHolds, ...]  # EVERY case of the allocation, sorted by case id


def _key_of(candidate: RankedCandidate) -> FlightKey:
    block = candidate.block
    return FlightKey(flight_number=block.flight_number, direction=block.direction, scheduled_time=block.scheduled_time)


def _check_input(allocation: Allocation, cases: list[CaseInfo], ranked: dict) -> dict[int, list[FlightKey]]:
    """The planned options per case id. A wrong input is a bug of the caller: ValueError."""
    planned = {entry.case_id: entry.options for entry in allocation.cases}
    if len(planned) != len(allocation.cases):
        raise ValueError("a case is listed twice in the allocation")
    if set(planned) != {c.case_id for c in cases}:
        raise ValueError("the allocation and the cases do not have the same case ids")
    for case_id, options in planned.items():
        if case_id not in ranked:
            raise ValueError("a case has no ranked list")
        listed = {_key_of(c) for c in ranked[case_id]}
        if len(options) > MAX_OPTIONS or len(set(options)) != len(options) or not set(options) <= listed:
            raise ValueError("a case has options that are not in its own ranked list")
    return planned


def _hold_one_slot(
    case: CaseInfo, candidates: list[RankedCandidate], planned: FlightKey, other: FlightKey | None,
    held: list[HeldOption], hold: HoldFn, now: datetime, new_time: datetime | None, delayed_flight: FlightKey | None,
) -> HeldOption | None:
    """Try the planned flight, then each later candidate of the same case, until one is held."""
    already_held = {_key_of(option.candidate) for option in held}
    start = [_key_of(c) for c in candidates].index(planned)
    for candidate in candidates[start:]:
        key = _key_of(candidate)
        if key in already_held or key == other:
            continue
        if key == delayed_flight:
            expires_at = delayed_flight_expiry(now, candidate.block.scheduled_time)
        else:
            expires_at = hold_expiry(now, candidate.block.scheduled_time, new_time)
        if expires_at <= now:
            continue  # too close to departure (or to the delayed flight, or a late retry): the hold would be over
        answer = hold(str(case.case_id), candidate.block, case.passenger_count, expires_at)
        # None is a 409 or a released hold; an old hold of a retry may also be over: try the next candidate.
        if answer is not None and answer.expires_at > now:
            return HeldOption(candidate=candidate, hold_id=answer.id, expires_at=answer.expires_at)
    return None  # the list is over: this option is missing


def hold_allocation(
    allocation: Allocation, cases: list[CaseInfo], ranked: dict[int, list[RankedCandidate]],
    hold: HoldFn, now: datetime, new_time: datetime | None = None, delayed_flight: FlightKey | None = None,
) -> HoldResult:
    """Make the holds of the plan: pass 1 (first options of all cases), then pass 2 (second options).
    cases are the OPEN cases of the job; ranked is the output of rank_candidates per case id."""
    check_utc(now, "now")
    planned = _check_input(allocation, cases, ranked)
    held: dict[int, list[HeldOption]] = {case.case_id: [] for case in cases}
    turns = {entry.case_id: entry.turn for entry in allocation.cases}
    ordered = sorted(order_cases(cases), key=lambda case: turns[case.case_id])  # stable: turn 0 keeps size order

    for slot in range(MAX_OPTIONS):  # slot 0 = all first options, slot 1 = all second options
        for case in ordered:
            options = planned[case.case_id]
            if slot >= len(options):
                continue  # the plan has no option for this slot: the fallback only repairs a failed hold
            other = options[1 - slot] if len(options) > 1 else None
            option = _hold_one_slot(case, ranked[case.case_id], options[slot], other, held[case.case_id], hold, now, new_time, delayed_flight)
            if option is not None:
                held[case.case_id].append(option)

    return HoldResult(cases=tuple(CaseHolds(case_id=cid, options=tuple(held[cid])) for cid in sorted(held)))
