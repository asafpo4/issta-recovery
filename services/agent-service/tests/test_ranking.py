from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import permutations

import pytest

from app.ranking import RankedCandidate, departure_shift, is_exempt, is_same_day, rank_candidates
from app.rules.amounts import AmountsTable, TierAmounts, load_amounts
from app.rules.cancellation import ALTERNATIVE_WINDOWS, NoticeBand, cancellation_amounts
from helpers import CANCELLED_TIME, cancelled_flight, seat_block

UTC = timezone.utc
HOUR = timedelta(hours=1)
SECOND = timedelta(seconds=1)

# A made-up table for the general tests (tier 1, 2026): refund 100, compensation 10 per passenger.
TABLE = AmountsTable({(2026, 1): TierAmounts(refund=Decimal("100"), compensation=Decimal("10"))})


def amounts_for(notice_before=timedelta(days=3), passengers=1, table=TABLE):
    # The real cancellation_amounts, with the cancelled flight at CANCELLED_TIME.
    return cancellation_amounts(passengers, 1, CANCELLED_TIME - notice_before, CANCELLED_TIME, table)


def shifted(shift, direction="D"):
    # A seat block at the cancelled flight's time plus the shift (ATH, the same flight number).
    return seat_block(when=CANCELLED_TIME + shift, direction=direction)


def exempt_at(shift, notice_before):
    [result] = rank_candidates(cancelled_flight(), [shifted(shift)], amounts_for(notice_before))
    return result.exempt


def order(result):
    return [r.block.flight_number for r in result]


# is_exempt: the window as data
@pytest.mark.parametrize("shift", [timedelta(0), timedelta(hours=-40), timedelta(hours=47), timedelta(days=-400)])
def test_is_exempt_with_no_window_is_always_true(shift):
    # Band 14 or more: no condition at all.
    assert is_exempt(shift, None) is True


@pytest.mark.parametrize(
    "shift,expected",
    [
        (-2 * HOUR, True),  # exactly 2h earlier: inside
        (-2 * HOUR - SECOND, False),  # 1 second more: outside
        (timedelta(0), True),
        (4 * HOUR, True),  # exactly 4h later: inside
        (4 * HOUR + SECOND, False),  # 1 second more: outside
    ],
)
def test_is_exempt_7_to_14_window(shift, expected):
    assert is_exempt(shift, ALTERNATIVE_WINDOWS[NoticeBand.NOTICE_7_TO_14]) is expected


@pytest.mark.parametrize(
    "shift,expected",
    [
        (-1 * HOUR, True),
        (-1 * HOUR - SECOND, False),
        (timedelta(0), True),
        (2 * HOUR, True),
        (2 * HOUR + SECOND, False),
    ],
)
def test_is_exempt_under_7_window(shift, expected):
    assert is_exempt(shift, ALTERNATIVE_WINDOWS[NoticeBand.NOTICE_UNDER_7]) is expected


# The same boundaries through rank_candidates, with the real band for each notice
@pytest.mark.parametrize(
    "shift,expected",
    [(-2 * HOUR, True), (-2 * HOUR - SECOND, False), (4 * HOUR, True), (4 * HOUR + SECOND, False)],
)
def test_band_7_to_14_boundaries_in_ranking(shift, expected):
    assert exempt_at(shift, timedelta(days=10)) is expected


@pytest.mark.parametrize(
    "shift,expected",
    [(-1 * HOUR, True), (-1 * HOUR - SECOND, False), (2 * HOUR, True), (2 * HOUR + SECOND, False)],
)
def test_band_under_7_boundaries_in_ranking(shift, expected):
    assert exempt_at(shift, timedelta(days=3)) is expected


def test_shift_zero_is_exempt_in_both_lower_bands():
    assert exempt_at(timedelta(0), timedelta(days=10)) is True
    assert exempt_at(timedelta(0), timedelta(days=3)) is True


@pytest.mark.parametrize("shift", [timedelta(hours=-40), timedelta(hours=47)])
def test_band_14_or_more_is_exempt_at_any_shift(shift):
    assert exempt_at(shift, timedelta(days=20)) is True


# Same day: the boundary is Israel midnight, not UTC midnight
@pytest.mark.parametrize(
    "when,expected",
    [
        (datetime(2026, 12, 7, 21, 59, 59, tzinfo=UTC), False),  # 23:59:59 in Israel on 12-07
        (datetime(2026, 12, 7, 22, 0, 0, tzinfo=UTC), True),  # 00:00 in Israel on 12-08
        (datetime(2026, 12, 8, 21, 59, 59, tzinfo=UTC), True),  # 23:59:59 in Israel on 12-08
        (datetime(2026, 12, 8, 22, 0, 0, tzinfo=UTC), False),  # 00:00 in Israel on 12-09
        (datetime(2026, 12, 8, 23, 30, tzinfo=UTC), False),  # same UTC date, another Israel day
        (datetime(2026, 12, 7, 23, 30, tzinfo=UTC), True),  # another UTC date, same Israel day
    ],
)
def test_same_day_winter_israel_midnight(when, expected):
    assert is_same_day(cancelled_flight(), seat_block(when=when)) is expected


SUMMER_CANCELLED = datetime(2026, 7, 15, 12, 0, tzinfo=UTC)  # Israel is UTC+3 in summer


@pytest.mark.parametrize(
    "when,expected",
    [
        (datetime(2026, 7, 14, 20, 59, 59, tzinfo=UTC), False),  # 23:59:59 in Israel on 07-14
        (datetime(2026, 7, 14, 21, 0, 0, tzinfo=UTC), True),  # 00:00 in Israel on 07-15
    ],
)
def test_same_day_summer_israel_midnight_is_2100z(when, expected):
    assert is_same_day(cancelled_flight(when=SUMMER_CANCELLED), seat_block(when=when)) is expected


# Shift and departure_shift
def test_departure_shift_is_block_minus_cancelled():
    assert departure_shift(cancelled_flight(), shifted(-3 * HOUR)) == -3 * HOUR
    assert departure_shift(cancelled_flight(), shifted(5 * HOUR)) == 5 * HOUR


def test_departure_shift_sign_for_an_earlier_block_is_negative():
    assert departure_shift(cancelled_flight(), shifted(-22 * HOUR)) < timedelta(0)


# Groups and order
def test_group_order_exempt_then_same_day_then_rest():
    # 3 days notice: window 1h earlier / 2h later.
    exempt = shifted(2 * HOUR)  # exempt, same Israel day
    same_day = shifted(timedelta(minutes=-61))  # not exempt, same Israel day (10:59Z is 12:59 in Israel)
    rest = shifted(22 * HOUR)  # not exempt, next Israel day
    result = rank_candidates(cancelled_flight(), [rest, same_day, exempt], amounts_for(timedelta(days=3)))

    assert [r.exempt for r in result] == [True, False, False]
    assert [r.same_day for r in result] == [True, True, False]
    assert result[0].block is exempt
    assert result[1].block is same_day
    assert result[2].block is rest


def test_the_group_beats_the_gap():
    # The far exempt one (2h later) comes before the near non-exempt one (61 minutes earlier).
    far_exempt = shifted(2 * HOUR)
    near_not_exempt = shifted(timedelta(minutes=-61))
    result = rank_candidates(cancelled_flight(), [near_not_exempt, far_exempt], amounts_for(timedelta(days=3)))

    assert result[0].block is far_exempt
    assert result[1].block is near_not_exempt


def test_inside_a_group_the_smaller_absolute_gap_is_first():
    # Both are not exempt and not same day. -20h is smaller than +22h in absolute value, so -20h first.
    later = shifted(22 * HOUR)
    earlier = shifted(-20 * HOUR)
    result = rank_candidates(cancelled_flight(), [later, earlier], amounts_for(timedelta(days=3)))

    assert result[0].block is earlier
    assert result[1].block is later


def test_inside_the_same_day_group_the_smaller_gap_is_first():
    small = shifted(timedelta(minutes=-61))  # 12:59 in Israel, same day
    big = shifted(3 * HOUR)  # 17:00 in Israel, same day
    result = rank_candidates(cancelled_flight(), [big, small], amounts_for(timedelta(days=3)))

    assert result[0].block is small
    assert result[1].block is big


def test_a_tie_on_the_gap_goes_to_the_earlier_scheduled_time():
    later = shifted(22 * HOUR)
    earlier = shifted(-22 * HOUR)
    result = rank_candidates(cancelled_flight(), [later, earlier], amounts_for(timedelta(days=3)))

    assert result[0].block is earlier
    assert result[1].block is later


def test_a_tie_on_gap_and_time_goes_to_the_flight_number_ascending():
    flight_200 = seat_block(when=CANCELLED_TIME + 22 * HOUR, number="6H200")
    flight_300 = seat_block(when=CANCELLED_TIME + 22 * HOUR, number="6H300")
    result = rank_candidates(cancelled_flight(), [flight_300, flight_200], amounts_for(timedelta(days=3)))

    assert order(result) == ["6H200", "6H300"]


@pytest.mark.parametrize("direction", ["D", "A"])
def test_the_order_is_the_same_for_arrivals(direction):
    exempt = shifted(2 * HOUR, direction)
    same_day = shifted(timedelta(minutes=-61), direction)
    rest = shifted(22 * HOUR, direction)
    flight = cancelled_flight(direction=direction)
    result = rank_candidates(flight, [rest, same_day, exempt], amounts_for(timedelta(days=3)))

    assert result[0].block is exempt
    assert result[1].block is same_day
    assert result[2].block is rest


# Fields
def test_exempt_candidate_gets_decimal_zero():
    [result] = rank_candidates(cancelled_flight(), [shifted(HOUR)], amounts_for(timedelta(days=3)))

    assert result.exempt is True
    assert result.compensation_amount == Decimal(0)
    assert isinstance(result.compensation_amount, Decimal)


def test_non_exempt_candidate_gets_the_full_amount_as_decimal():
    [result] = rank_candidates(cancelled_flight(), [shifted(22 * HOUR)], amounts_for(timedelta(days=3)))

    assert result.exempt is False
    assert result.compensation_amount == Decimal("10")
    assert isinstance(result.compensation_amount, Decimal)


def test_compensation_for_two_passengers_is_twice_the_amount_for_one():
    one = rank_candidates(cancelled_flight(), [shifted(22 * HOUR)], amounts_for(timedelta(days=3), passengers=1))
    two = rank_candidates(cancelled_flight(), [shifted(22 * HOUR)], amounts_for(timedelta(days=3), passengers=2))

    assert two[0].compensation_amount == 2 * one[0].compensation_amount
    assert two[0].compensation_amount == Decimal("20")


def test_same_day_is_reported_for_an_exempt_candidate_too():
    [result] = rank_candidates(cancelled_flight(), [shifted(HOUR)], amounts_for(timedelta(days=3)))

    assert result.exempt is True
    assert result.same_day is True


def test_ranked_candidate_fields():
    [result] = rank_candidates(cancelled_flight(), [shifted(-HOUR)], amounts_for(timedelta(days=3)))

    assert isinstance(result, RankedCandidate)
    assert result.block == shifted(-HOUR)
    assert result.departure_shift == -HOUR


def test_ranked_candidate_is_frozen():
    [result] = rank_candidates(cancelled_flight(), [shifted(HOUR)], amounts_for(timedelta(days=3)))

    with pytest.raises(FrozenInstanceError):
        result.exempt = False


# Shape
def test_empty_input_gives_an_empty_list():
    assert rank_candidates(cancelled_flight(), [], amounts_for()) == []


def test_input_list_is_not_changed_and_a_new_list_is_returned():
    candidates = [shifted(22 * HOUR), shifted(HOUR), shifted(timedelta(minutes=-61))]
    before = list(candidates)

    result = rank_candidates(cancelled_flight(), candidates, amounts_for(timedelta(days=3)))

    assert candidates == before
    assert result is not candidates


def test_five_candidates_in_five_out_none_cut():
    candidates = [shifted(h * HOUR) for h in (-30, -10, 1, 12, 40)]

    result = rank_candidates(cancelled_flight(), candidates, amounts_for(timedelta(days=3)))

    assert len(result) == 5
    assert {id(r.block) for r in result} == {id(b) for b in candidates}


# REAL NUMBERS: flight 565 on 2026-12-03, ATH (tier 1), 2 passengers, the shipped table
REAL_CANCELLED = cancelled_flight(
    when=datetime(2026, 12, 3, 16, 20, tzinfo=UTC), number="565", direction="D", airport="ATH"
)
REAL_BLOCKS = [
    seat_block(when=datetime(2026, 12, 3, 8, 10, tzinfo=UTC), number="563", free=14, sold=6),
    seat_block(when=datetime(2026, 12, 3, 15, 45, tzinfo=UTC), number="569", free=14, sold=6),
    seat_block(when=datetime(2026, 12, 4, 7, 0, tzinfo=UTC), number="561", free=14, sold=6),
    seat_block(when=datetime(2026, 12, 4, 13, 25, tzinfo=UTC), number="565", free=14, sold=6),
]


def real_amounts(notice_before):
    return cancellation_amounts(
        2, 1, REAL_CANCELLED.scheduled_time - notice_before, REAL_CANCELLED.scheduled_time, load_amounts()
    )


def test_real_full_compensation_is_3060():
    assert real_amounts(timedelta(days=3)).compensation_amount == Decimal("3060")


def test_real_shifts_and_same_day():
    shifts = {b.flight_number: departure_shift(REAL_CANCELLED, b) for b in REAL_BLOCKS}
    same_day = {b.flight_number: is_same_day(REAL_CANCELLED, b) for b in REAL_BLOCKS}

    assert shifts == {
        "563": timedelta(hours=-8, minutes=-10),
        "569": timedelta(minutes=-35),
        "561": timedelta(hours=14, minutes=40),
        "565": timedelta(hours=21, minutes=5),
    }
    assert same_day == {"563": True, "569": True, "561": False, "565": False}


@pytest.mark.parametrize(
    "notice_before,exempt_by_number",
    [
        (timedelta(days=20), {"569": True, "563": True, "561": True, "565": True}),
        (timedelta(days=10), {"569": True, "563": False, "561": False, "565": False}),
        (timedelta(days=3), {"569": True, "563": False, "561": False, "565": False}),
    ],
    ids=["20-days", "10-days", "3-days"],
)
def test_real_ranking_for_each_band(notice_before, exempt_by_number):
    result = rank_candidates(REAL_CANCELLED, REAL_BLOCKS, real_amounts(notice_before))

    assert order(result) == ["569", "563", "561", "565"]
    assert {r.block.flight_number: r.exempt for r in result} == exempt_by_number
    for r in result:
        if r.exempt:
            assert r.compensation_amount == Decimal(0)
        elif r.block.flight_number == "563":  # 8h10 earlier: an earlier arrival is no delay, so half (6(b))
            assert r.compensation_amount == Decimal("1530")
            assert r.half is True
        else:
            assert r.compensation_amount == Decimal("3060")
            assert r.half is False


@pytest.mark.parametrize("arrangement", list(permutations(range(4))))
def test_real_shuffled_input_gives_the_same_output(arrangement):
    shuffled = [REAL_BLOCKS[i] for i in arrangement]

    result = rank_candidates(REAL_CANCELLED, shuffled, real_amounts(timedelta(days=10)))

    assert order(result) == ["569", "563", "561", "565"]
