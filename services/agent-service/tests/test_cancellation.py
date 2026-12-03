from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.rules.amounts import AmountsNotFound, AmountsTable, TierAmounts
from app.rules.cancellation import (
    ALTERNATIVE_WINDOWS,
    AlternativeWindow,
    NoticeBand,
    cancellation_amounts,
    notice_band,
)

UTC = timezone.utc
FLIGHT = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)

# A made-up table, so these tests do not depend on the shipped numbers.
TABLE = AmountsTable(
    {
        (2026, 1): TierAmounts(refund=Decimal("100"), compensation=Decimal("10")),
        (2026, 2): TierAmounts(refund=Decimal("200"), compensation=Decimal("20")),
        (2026, 3): TierAmounts(refund=Decimal("300"), compensation=Decimal("30")),
        (2027, 1): TierAmounts(refund=Decimal("111"), compensation=Decimal("11")),
    }
)


def notice(**before_flight):
    return FLIGHT - timedelta(**before_flight)


# Bands
def test_band_names():
    assert [band.name for band in NoticeBand] == ["NOTICE_14_OR_MORE", "NOTICE_7_TO_14", "NOTICE_UNDER_7"]


@pytest.mark.parametrize(
    "before_flight,band",
    [
        (timedelta(days=30), NoticeBand.NOTICE_14_OR_MORE),
        (timedelta(days=14), NoticeBand.NOTICE_14_OR_MORE),  # exactly 14 days is exempt
        (timedelta(days=14) - timedelta(seconds=1), NoticeBand.NOTICE_7_TO_14),
        (timedelta(days=7), NoticeBand.NOTICE_7_TO_14),  # exactly 7 days is in the 7 to 14 band
        (timedelta(days=7) - timedelta(seconds=1), NoticeBand.NOTICE_UNDER_7),
        (timedelta(hours=1), NoticeBand.NOTICE_UNDER_7),
        (timedelta(0), NoticeBand.NOTICE_UNDER_7),
        (timedelta(hours=-3), NoticeBand.NOTICE_UNDER_7),  # a notice after departure, no error
    ],
)
def test_notice_band_boundaries(before_flight, band):
    assert notice_band(FLIGHT - before_flight, FLIGHT) == band


def test_notice_is_the_exact_timedelta_not_calendar_days():
    # 13 days 23 hours before: calendar dates are 14 days apart, but the notice is under 14 days.
    assert notice_band(FLIGHT - timedelta(days=13, hours=23), FLIGHT) == NoticeBand.NOTICE_7_TO_14


@pytest.mark.parametrize(
    "bad",
    [datetime(2026, 12, 1, 12, 0), datetime(2026, 12, 1, 14, 0, tzinfo=timezone(timedelta(hours=2)))],
    ids=["naive", "plus-2h"],
)
def test_notice_at_must_be_utc(bad):
    with pytest.raises(ValueError):
        notice_band(bad, FLIGHT)


def test_scheduled_time_must_be_utc():
    with pytest.raises(ValueError):
        notice_band(notice(days=20), datetime(2026, 12, 20, 14, 0, tzinfo=timezone(timedelta(hours=2))))


# The windows are data (section 6(c), from the mentor's notes); the check against an alternative comes in 4.5.
def test_windows_values():
    assert ALTERNATIVE_WINDOWS[NoticeBand.NOTICE_14_OR_MORE] is None  # always exempt, no condition
    assert ALTERNATIVE_WINDOWS[NoticeBand.NOTICE_7_TO_14] == AlternativeWindow(
        max_earlier_departure=timedelta(hours=2), max_later_arrival=timedelta(hours=4)
    )
    assert ALTERNATIVE_WINDOWS[NoticeBand.NOTICE_UNDER_7] == AlternativeWindow(
        max_earlier_departure=timedelta(hours=1), max_later_arrival=timedelta(hours=2)
    )


def test_every_band_has_a_window_entry():
    assert set(ALTERNATIVE_WINDOWS) == set(NoticeBand)


# Amounts
@pytest.mark.parametrize("tier,refund,comp", [(1, "100", "10"), (2, "200", "20"), (3, "300", "30")])
@pytest.mark.parametrize("passengers", [1, 2])
def test_full_amounts_times_passengers(tier, refund, comp, passengers):
    result = cancellation_amounts(passengers, tier, notice(days=3), FLIGHT, TABLE)

    assert result.refund_amount == Decimal(refund) * passengers
    assert result.compensation_amount == Decimal(comp) * passengers
    assert result.notice_band == NoticeBand.NOTICE_UNDER_7
    assert result.alternative_window == ALTERNATIVE_WINDOWS[NoticeBand.NOTICE_UNDER_7]


def test_notice_7_to_14_owes_the_full_compensation_if_no_alternative_qualifies():
    result = cancellation_amounts(2, 2, notice(days=10), FLIGHT, TABLE)

    assert result.notice_band == NoticeBand.NOTICE_7_TO_14
    assert result.compensation_amount == Decimal("40")
    assert result.alternative_window == ALTERNATIVE_WINDOWS[NoticeBand.NOTICE_7_TO_14]


def test_notice_14_or_more_owes_no_compensation_but_the_refund_stays():
    result = cancellation_amounts(2, 3, notice(days=14), FLIGHT, TABLE)

    assert result.compensation_amount == Decimal("0")
    assert result.refund_amount == Decimal("600")
    assert result.alternative_window is None


@pytest.mark.parametrize("days", [30, 14, 10, 7, 3, 0])
def test_refund_does_not_depend_on_the_notice(days):
    assert cancellation_amounts(1, 1, notice(days=days), FLIGHT, TABLE).refund_amount == Decimal("100")


def test_amounts_are_decimal_never_float():
    result = cancellation_amounts(2, 1, notice(days=3), FLIGHT, TABLE)

    assert isinstance(result.refund_amount, Decimal)
    assert isinstance(result.compensation_amount, Decimal)


def test_shipped_2026_table_with_real_numbers():
    from app.rules.amounts import load_amounts

    result = cancellation_amounts(2, 3, notice(days=3), FLIGHT, load_amounts())

    assert result.refund_amount == Decimal("6120")  # 2 x 3,060
    assert result.compensation_amount == Decimal("7340")  # 2 x 3,670


# The year
def test_the_flight_year_picks_the_row():
    flight_2027 = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)

    result = cancellation_amounts(1, 1, flight_2027 - timedelta(days=3), flight_2027, TABLE)

    assert result.amounts_year == 2027
    assert result.refund_amount == Decimal("111")


def test_the_year_is_the_israel_year_not_the_utc_year():
    # 2026-12-31 22:30 UTC is 2027-01-01 00:30 in Israel.
    flight = datetime(2026, 12, 31, 22, 30, tzinfo=UTC)

    result = cancellation_amounts(1, 1, flight - timedelta(days=3), flight, TABLE)

    assert result.amounts_year == 2027


def test_a_missing_year_raises_and_never_falls_back():
    flight_2028 = datetime(2028, 3, 1, 12, 0, tzinfo=UTC)

    with pytest.raises(AmountsNotFound):
        cancellation_amounts(1, 1, flight_2028 - timedelta(days=3), flight_2028, TABLE)


def test_a_missing_tier_for_the_year_raises():
    flight_2027 = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)

    with pytest.raises(AmountsNotFound):
        cancellation_amounts(1, 2, flight_2027 - timedelta(days=3), flight_2027, TABLE)


# Inputs
@pytest.mark.parametrize("bad", [0, -1, 1.5, True, "2", None])
def test_bad_passenger_count_is_refused(bad):
    with pytest.raises(ValueError):
        cancellation_amounts(bad, 1, notice(days=3), FLIGHT, TABLE)


def test_times_must_be_utc_in_cancellation_amounts():
    with pytest.raises(ValueError):
        cancellation_amounts(1, 1, datetime(2026, 12, 1), FLIGHT, TABLE)
