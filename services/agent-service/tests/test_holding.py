"""The hold step: hold_expiry and hold_allocation, with a fake hold function (no network)."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.allocation import Allocation, CaseAllocation, FlightKey, allocate, build_problem
from app.candidates import find_candidates
from app.holding import (
    BEFORE_DEPARTURE_MARGIN,
    HOLD_MAX_LIFETIME,
    CaseHolds,
    HeldOption,
    HoldResult,
    hold_allocation,
    hold_expiry,
)
from app.jobs import CaseInfo
from app.ranking import RankedCandidate, rank_candidates
from app.rules.amounts import load_amounts
from app.rules.cancellation import cancellation_amounts
from app.suppliers import Hold, SupplierError
from helpers import cancelled_flight, seat_block

UTC = timezone.utc
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


# ---------------------------------------------------------------- hold_expiry
def test_the_two_numbers_are_named_constants():
    assert HOLD_MAX_LIFETIME == timedelta(hours=24)  # spec line 33: "a hold ends after 24h"
    assert BEFORE_DEPARTURE_MARGIN == timedelta(hours=3)  # "3h before the alternative departs"


@pytest.mark.parametrize(
    "departure_after, expected_after",
    [
        (timedelta(hours=27), timedelta(hours=24)),  # exactly 27h: both rules agree
        (timedelta(hours=27, minutes=1), timedelta(hours=24)),  # just over: 24h is first
        (timedelta(hours=26, minutes=59), timedelta(hours=23, minutes=59)),  # just under: departure - 3h
        (timedelta(hours=100), timedelta(hours=24)),
        (timedelta(hours=4), timedelta(hours=1)),  # the nearest candidate allowed by 4.4
        (timedelta(hours=2), timedelta(hours=-1)),  # less than 3h away: before "now", no clamp
    ],
)
def test_hold_expiry_is_the_earlier_of_the_two(departure_after, expected_after):
    assert hold_expiry(NOW, NOW + departure_after) == NOW + expected_after


@pytest.mark.parametrize("which", ["now", "departure"])
@pytest.mark.parametrize("bad", [datetime(2026, 12, 3, 12, 0), datetime(2026, 12, 3, 14, 0, tzinfo=timezone(timedelta(hours=2)))])
def test_hold_expiry_refuses_a_time_that_is_not_utc(which, bad):
    good = NOW + timedelta(days=1)
    args = {"now": (bad, good), "departure": (NOW, bad)}[which]
    with pytest.raises(ValueError):
        hold_expiry(*args)


def test_hold_expiry_gives_the_same_answer_every_time():
    departure = NOW + timedelta(hours=30)
    assert hold_expiry(NOW, departure) == hold_expiry(NOW, departure)


# ---------------------------------------------------------------- helpers: a fake for the supplier
BASE = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


def candidate(name, hours=None):
    # A flight has ONE time: by default it comes from the name (A = 3h after BASE, B = 4h, ...).
    hours = 3 + ord(name) - ord("A") if hours is None else hours
    block = seat_block(when=BASE + timedelta(hours=hours), number=name, free=99)
    return RankedCandidate(block=block, compensation_amount=Decimal(0), exempt=True, same_day=True,
                           departure_shift=timedelta(hours=hours))


def key_of(c: RankedCandidate) -> FlightKey:
    b = c.block
    return FlightKey(flight_number=b.flight_number, direction=b.direction, scheduled_time=b.scheduled_time)


def case_info(cid, passengers=1):
    return CaseInfo(case_id=cid, status="OPEN", booking_id=cid * 10, passenger_count=passengers,
                    package_price="100.00", leg="outbound")


class FakeSeats:
    """Stands for suppliers-sim: free seats per flight number, a call log, a ledger of holds.

    refuse_first: flight numbers whose FIRST call is answered 409 (and changes nothing).
    The same case and flight again gives the same hold, like the real service.
    """

    def __init__(self, free: dict, refuse_first=(), fail_on_call=None):
        self.free = dict(free)
        self.refuse_first = set(refuse_first)
        self.fail_on_call = fail_on_call
        self.log = []  # (case_id text, flight_number, passengers, expires_at)
        self.holds = {}  # (case_id text, flight_number) -> Hold
        self.answers_expiry_shift = timedelta(0)

    def __call__(self, case_id, block, passengers, expires_at):
        self.log.append((case_id, block.flight_number, passengers, expires_at))
        if self.fail_on_call == len(self.log):
            raise SupplierError("suppliers-sim answered status 503")
        key = (case_id, block.flight_number)
        if key in self.holds:
            return self.holds[key]
        if block.flight_number in self.refuse_first:
            self.refuse_first.discard(block.flight_number)
            return None
        if self.free[block.flight_number] < passengers:
            return None
        self.free[block.flight_number] -= passengers
        hold = Hold(id=len(self.holds) + 1, case_id=case_id, flight_number=block.flight_number,
                    direction=block.direction, scheduled_time=block.scheduled_time, passengers=passengers,
                    status="HELD", created_at=NOW, expires_at=expires_at + self.answers_expiry_shift)
        self.holds[key] = hold
        return hold

    def calls(self):
        return [(case_id, flight) for case_id, flight, _, _ in self.log]


def plan_of(ranked, plan):
    """An Allocation from {case_id: [flight names]}; the keys come from the ranked lists."""
    keys = {c.block.flight_number: key_of(c) for lst in ranked.values() for c in lst}
    return Allocation(cases=[CaseAllocation(case_id=cid, options=[keys[n] for n in names])
                             for cid, names in sorted(plan.items())])


def run(spec, plan, free, refuse_first=(), now=NOW, fail_on_call=None):
    """spec: {case_id: (passengers, [ranked flight names])}; plan: {case_id: [planned names]}."""
    ranked = {cid: [candidate(n) for n in names] for cid, (_, names) in spec.items()}
    cases = [case_info(cid, pax) for cid, (pax, _) in spec.items()]
    fake = FakeSeats(free, refuse_first, fail_on_call)
    result = hold_allocation(plan_of(ranked, plan), cases, ranked, fake, now)
    return result, fake


def names(result: HoldResult) -> dict:
    return {c.case_id: [o.candidate.block.flight_number for o in c.options] for c in result.cases}


ALL_FREE = {"A": 50, "B": 50, "C": 50, "D": 50}


# ---------------------------------------------------------------- the two passes
def test_all_first_options_are_held_before_any_second_option():
    spec = {1: (2, ["A", "B"]), 2: (1, ["A", "B"])}
    result, fake = run(spec, {1: ["A", "B"], 2: ["A", "B"]}, ALL_FREE)

    assert fake.calls() == [("1", "A"), ("2", "A"), ("1", "B"), ("2", "B")]
    assert names(result) == {1: ["A", "B"], 2: ["A", "B"]}


def test_cases_go_by_passenger_count_large_to_small_then_case_id_in_each_pass():
    spec = {3: (1, ["A", "B"]), 1: (1, ["A", "B"]), 2: (3, ["A", "B"])}
    _, fake = run(spec, {1: ["A", "B"], 2: ["A", "B"], 3: ["A", "B"]}, ALL_FREE)

    assert [c for c, _ in fake.calls()] == ["2", "1", "3", "2", "1", "3"]


def test_the_case_id_goes_out_as_text_and_the_passenger_count_with_it():
    _, fake = run({12: (3, ["A"])}, {12: ["A"]}, ALL_FREE)

    assert fake.log[0][0] == "12"
    assert fake.log[0][2] == 3


def test_expires_at_is_asked_with_the_rule_and_the_answer_is_what_is_kept():
    ranked = {1: [candidate("A", hours=2)]}
    fake = FakeSeats(ALL_FREE)
    fake.answers_expiry_shift = timedelta(minutes=5)  # the supplier answers a different time
    result = hold_allocation(plan_of(ranked, {1: ["A"]}), [case_info(1)], ranked, fake, BASE - timedelta(days=2))

    asked = fake.log[0][3]
    assert asked == hold_expiry(BASE - timedelta(days=2), BASE + timedelta(hours=2))
    option = result.cases[0].options[0]
    assert option.expires_at == asked + timedelta(minutes=5)


def test_the_result_has_the_candidate_the_hold_id_and_the_expiry():
    ranked = {1: [candidate("A")]}
    fake = FakeSeats(ALL_FREE)
    result = hold_allocation(plan_of(ranked, {1: ["A"]}), [case_info(1)], ranked, fake, NOW)

    option = result.cases[0].options[0]
    assert option == HeldOption(candidate=ranked[1][0], hold_id=1, expires_at=fake.holds[("1", "A")].expires_at)
    assert result.cases[0].case_id == 1


def test_the_result_lists_every_case_sorted_by_case_id():
    spec = {5: (1, ["A"]), 2: (1, ["A"]), 9: (1, ["A"])}
    result, _ = run(spec, {5: ["A"], 2: ["A"], 9: []}, ALL_FREE)

    assert [c.case_id for c in result.cases] == [2, 5, 9]
    assert names(result) == {2: ["A"], 5: ["A"], 9: []}


def test_a_case_with_no_planned_option_makes_no_call_and_is_listed_empty():
    result, fake = run({1: (1, ["A"])}, {1: []}, ALL_FREE)

    assert fake.log == []
    assert result.cases == (CaseHolds(case_id=1, options=()),)


def test_a_case_planned_with_one_option_gets_no_second_hold():
    result, fake = run({1: (1, ["A", "B", "C"])}, {1: ["A"]}, ALL_FREE)

    assert fake.calls() == [("1", "A")]
    assert names(result) == {1: ["A"]}


# ---------------------------------------------------------------- the conflict fallback
def test_a_conflict_takes_the_next_candidate_of_the_same_case():
    result, fake = run({1: (1, ["A", "B", "C"])}, {1: ["A"]}, ALL_FREE, refuse_first={"A"})

    assert fake.calls() == [("1", "A"), ("1", "B")]
    assert names(result) == {1: ["B"]}


def test_the_fallback_never_takes_the_planned_flight_of_the_other_slot():
    # Plan: A then B. A is refused. B is the planned second option, so the fallback jumps over it to C.
    result, fake = run({1: (1, ["A", "B", "C"])}, {1: ["A", "B"]}, ALL_FREE, refuse_first={"A"})

    assert fake.calls() == [("1", "A"), ("1", "C"), ("1", "B")]
    assert names(result) == {1: ["C", "B"]}


def test_the_fallback_never_takes_a_flight_already_held_for_the_case():
    # A and B are refused. Slot 1 falls back to C. Slot 2 (planned B) is refused and must skip C: it takes D.
    result, fake = run({1: (1, ["A", "B", "C", "D"])}, {1: ["A", "B"]}, ALL_FREE, refuse_first={"A", "B"})

    assert fake.calls() == [("1", "A"), ("1", "C"), ("1", "B"), ("1", "D")]
    assert names(result) == {1: ["C", "D"]}


def test_the_fallback_goes_forward_from_the_failed_flight_not_from_the_top():
    # The plan is B. B is refused. A comes before B in the list, so it is NOT tried.
    result, fake = run({1: (1, ["A", "B", "C"])}, {1: ["B"]}, ALL_FREE, refuse_first={"B"})

    assert fake.calls() == [("1", "B"), ("1", "C")]
    assert names(result) == {1: ["C"]}


def test_a_conflict_on_the_last_candidate_leaves_the_option_missing():
    # Plan A, B. A refused: B is excluded (planned for slot 2), the list is over, so slot 1 is empty.
    # Slot 2 then holds B: the case has one option.
    result, fake = run({1: (1, ["A", "B"])}, {1: ["A", "B"]}, ALL_FREE, refuse_first={"A"})

    assert fake.calls() == [("1", "A"), ("1", "B")]
    assert names(result) == {1: ["B"]}


def test_a_case_with_no_seat_anywhere_is_listed_empty():
    result, fake = run({1: (2, ["A", "B"])}, {1: ["A", "B"]}, {"A": 1, "B": 1})

    assert names(result) == {1: []}
    # Slot 1: A is refused and B is skipped (planned for slot 2), so the list is over. Slot 2: B is refused.
    assert fake.calls() == [("1", "A"), ("1", "B")]


def test_a_conflict_in_the_second_slot_with_nothing_after_it_keeps_the_first_option():
    result, _ = run({1: (1, ["A", "B"])}, {1: ["A", "B"]}, ALL_FREE, refuse_first={"B"})

    assert names(result) == {1: ["A"]}


def test_a_cancelled_flight_is_a_conflict_like_a_full_one():
    # Both are a 409 for the client (None), so the step cannot tell them apart and does not need to.
    result, _ = run({1: (1, ["A", "B"])}, {1: ["A"]}, {"A": 0, "B": 5})

    assert names(result) == {1: ["B"]}


def test_two_options_of_one_case_are_always_on_different_flights():
    spec = {cid: (cid % 3 + 1, ["A", "B", "C", "D"]) for cid in range(1, 9)}
    plan = {cid: ["A", "B"] for cid in spec}
    result, _ = run(spec, plan, {"A": 6, "B": 6, "C": 6, "D": 6}, refuse_first={"A"})

    for case in result.cases:
        flights = [o.candidate.block.flight_number for o in case.options]
        assert len(flights) == len(set(flights)) <= 2


# ---------------------------------------------------------------- errors and purity
def test_a_supplier_error_leaves_the_function_and_the_calls_made_stay_on_the_log():
    spec = {1: (1, ["A", "B"]), 2: (1, ["A", "B"])}
    ranked = {cid: [candidate(n) for n in ns] for cid, (_, ns) in spec.items()}
    fake = FakeSeats(ALL_FREE, fail_on_call=3)

    with pytest.raises(SupplierError):
        hold_allocation(plan_of(ranked, {1: ["A", "B"], 2: ["A", "B"]}), [case_info(1), case_info(2)], ranked, fake, NOW)

    assert len(fake.log) == 3
    assert len(fake.holds) == 2  # nothing is released


def test_the_same_input_gives_the_same_output():
    spec = {1: (2, ["A", "B", "C"]), 2: (3, ["A", "B", "C"]), 3: (1, ["B", "C"])}
    plan = {1: ["A", "B"], 2: ["A", "C"], 3: ["B"]}

    first, fake_1 = run(spec, plan, {"A": 4, "B": 3, "C": 3}, refuse_first={"A"})
    second, fake_2 = run(spec, plan, {"A": 4, "B": 3, "C": 3}, refuse_first={"A"})

    assert first == second
    assert fake_1.log == fake_2.log


def test_the_input_is_not_changed():
    ranked = {1: [candidate("A"), candidate("B")]}
    allocation = plan_of(ranked, {1: ["A", "B"]})
    cases = [case_info(1)]
    before = (allocation.model_copy(deep=True), list(ranked[1]), list(cases))

    hold_allocation(allocation, cases, ranked, FakeSeats(ALL_FREE, refuse_first={"A"}), NOW)

    assert allocation == before[0]
    assert ranked[1] == before[1]
    assert cases == before[2]


def test_a_planned_flight_that_is_not_in_the_cases_list_is_a_bug():
    ranked = {1: [candidate("A")]}
    other = {1: [candidate("B")]}
    with pytest.raises(ValueError):
        hold_allocation(plan_of(other, {1: ["B"]}), [case_info(1)], ranked, FakeSeats(ALL_FREE), NOW)


def test_a_case_missing_from_the_ranked_lists_or_the_cases_is_a_bug():
    ranked = {1: [candidate("A")]}
    allocation = plan_of(ranked, {1: ["A"]})
    with pytest.raises(ValueError):
        hold_allocation(allocation, [case_info(1), case_info(2)], ranked, FakeSeats(ALL_FREE), NOW)
    with pytest.raises(ValueError):
        hold_allocation(allocation, [], ranked, FakeSeats(ALL_FREE), NOW)


def test_a_naive_now_is_refused():
    ranked = {1: [candidate("A")]}
    with pytest.raises(ValueError):
        hold_allocation(plan_of(ranked, {1: ["A"]}), [case_info(1)], ranked, FakeSeats(ALL_FREE), datetime(2026, 12, 2))


# ---------------------------------------------------------------- REAL NUMBERS: flight 565 on 2026-12-03
# The same data as the 4.6 test: cancelled 565 D 2026-12-03 16:20Z, 14 free seats on each of 569, 563, 561, 565.
REAL_CANCELLED = cancelled_flight(when=datetime(2026, 12, 3, 16, 20, tzinfo=UTC), number="565", direction="D", airport="ATH")
REAL_BLOCKS = [
    seat_block(when=datetime(2026, 12, 3, 8, 10, tzinfo=UTC), number="563", free=14, sold=6),
    seat_block(when=datetime(2026, 12, 3, 15, 45, tzinfo=UTC), number="569", free=14, sold=6),
    seat_block(when=datetime(2026, 12, 4, 7, 0, tzinfo=UTC), number="561", free=14, sold=6),
    seat_block(when=datetime(2026, 12, 4, 13, 25, tzinfo=UTC), number="565", free=14, sold=6),
]
REAL_NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
REAL_CASES = [(1, 2), (2, 6), (3, 4), (4, 1), (5, 5), (6, 3), (7, 6), (8, 2), (9, 4), (10, 3)]
REAL_FREE = {"569": 14, "563": 14, "561": 14, "565": 14}


def real_input():
    table = load_amounts()
    cases, ranked = [], {}
    for cid, passengers in REAL_CASES:
        cases.append(case_info(cid, passengers))
        amounts = cancellation_amounts(passengers, 1, REAL_CANCELLED.scheduled_time - timedelta(days=3),
                                       REAL_CANCELLED.scheduled_time, table)
        candidates = find_candidates(REAL_CANCELLED, passengers, REAL_BLOCKS, REAL_NOW)
        ranked[cid] = rank_candidates(REAL_CANCELLED, candidates, amounts)
    return cases, ranked, allocate(build_problem(cases, ranked))


def real_run(refuse_first=()):
    cases, ranked, allocation = real_input()
    fake = FakeSeats(REAL_FREE, refuse_first)
    return hold_allocation(allocation, cases, ranked, fake, REAL_NOW), fake, allocation


def check_real_invariants(result, fake):
    passengers = dict(REAL_CASES)
    left = dict(REAL_FREE)
    for case in result.cases:
        flights = [o.candidate.block.flight_number for o in case.options]
        assert len(flights) == len(set(flights)) <= 2
        for flight in flights:
            left[flight] -= passengers[case.case_id]
    assert min(left.values()) >= 0  # no flight holds more than its 14 free seats
    assert left == fake.free  # the fake's own seat count agrees with the result


def test_real_numbers_a_fake_that_accepts_everything_holds_exactly_the_plan():
    result, fake, allocation = real_run()

    assert names(result) == {c.case_id: [o.flight_number for o in c.options] for c in allocation.cases}
    assert names(result) == {1: ["569"], 2: ["569", "561"], 3: ["563"], 4: ["563"], 5: ["563", "565"],
                             6: ["561", "565"], 7: ["569", "565"], 8: ["561"], 9: ["563"], 10: ["561"]}
    assert fake.free == {"569": 0, "563": 0, "561": 0, "565": 0}  # all 56 seats are held
    check_real_invariants(result, fake)
    assert len(fake.log) == 14  # 10 first options and 4 second options, no conflict, no retry


def test_real_numbers_all_first_calls_come_before_all_second_calls():
    result, fake, allocation = real_run()

    plan_first = {c.case_id: c.options[0].flight_number for c in allocation.cases if c.options}
    plan_second = {c.case_id: c.options[1].flight_number for c in allocation.cases if len(c.options) > 1}
    log = fake.calls()
    last_first = max(i for i, (cid, f) in enumerate(log) if plan_first[int(cid)] == f)
    first_second = min(i for i, (cid, f) in enumerate(log) if plan_second.get(int(cid)) == f)
    assert last_first < first_second
    assert len(result.cases) == 10


def test_real_numbers_when_the_first_hold_of_flight_569_is_refused():
    result, fake, _ = real_run(refuse_first={"569"})

    # Worked by hand. Case 2 (6 passengers) asks 569 first and is refused, so it takes 563.
    # 563 then fills up (6 + 5 + 1 = 12 of 14), so cases 3 and 9 (4 each) fall back to 561,
    # and case 8 (2) falls back from a full 561 to 565. In pass 2, case 2 falls back from a full
    # 561 to 565, and cases 5 and 6 find 565 full and are left with one option.
    assert names(result) == {1: ["569"], 2: ["563", "565"], 3: ["561"], 4: ["563"], 5: ["563"],
                             6: ["561"], 7: ["569", "565"], 8: ["565"], 9: ["561"], 10: ["561"]}
    assert fake.calls() == [
        ("2", "569"), ("2", "563"), ("7", "569"), ("5", "563"), ("3", "563"), ("3", "561"), ("9", "563"),
        ("9", "561"), ("6", "561"), ("10", "561"), ("1", "569"), ("8", "561"), ("8", "565"), ("4", "563"),
        ("2", "561"), ("2", "565"), ("7", "565"), ("5", "565"), ("6", "565"),
    ]
    assert fake.free == {"569": 6, "563": 2, "561": 0, "565": 0}
    check_real_invariants(result, fake)


def test_real_numbers_the_same_run_twice_is_the_same():
    first, fake_1, _ = real_run(refuse_first={"569"})
    second, fake_2, _ = real_run(refuse_first={"569"})

    assert first == second
    assert fake_1.log == fake_2.log
