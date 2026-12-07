"""The hotel cost rules: pure functions, table driven. Times are Israel time; the month is December 2026."""

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app.jobs import HotelStay
from app.rules.hotel import outcome_for_flight, outcome_for_refund, repair_expenses, stay_dates, within_cap

ISRAEL = ZoneInfo("Asia/Jerusalem")


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=ISRAEL)


# The SAME cases as trips-service tests/test_hotel.py::test_stay_dates: both services must agree.
@pytest.mark.parametrize(
    "outbound, back, check_in, check_out",
    [
        (at(10, 9), at(15, 18), 10, 15),
        (at(10, 23), at(15, 18), 10, 15),
        (at(10, 3), at(15, 18), 10, 15),
        (at(10, 2), at(15, 18), 9, 15),
        (at(10, 9), at(16, 2), 10, 15),
    ],
)
def test_stay_dates(outbound, back, check_in, check_out):
    assert stay_dates(outbound, back) == (date(2026, 12, check_in), date(2026, 12, check_out))


def stay(nightly="600", free=False):
    return HotelStay(check_in=date(2026, 12, 10), check_out=date(2026, 12, 15), nightly_price=nightly,
                     free_cancel_until=date(2026, 12, 10) if free else date(2025, 12, 10))


OUTBOUND, BACK, NOTICE = at(10, 9), at(15, 18), at(8, 9)


# new departure -> (check in, nights lost, extra nights, late arrival, cost)
@pytest.mark.parametrize(
    "new_time, check_in, lost, extra, late, cost",
    [
        (at(10, 20), 10, 0, 0, True, 0),
        (at(11, 2), 10, 0, 0, True, 0),  # lands 05:00: still the first night
        (at(11, 9), 11, 1, 0, True, 600),
        (at(12, 9), 12, 2, 0, True, 600),  # two lost nights cost one night
        (at(9, 9), 9, 0, 1, False, 600),
        (at(8, 9), 8, 0, 2, False, 1200),
        (at(10, 7), 10, 0, 0, False, 0),
    ],
)
def test_outbound(new_time, check_in, lost, extra, late, cost):
    outcome = outcome_for_flight(stay(), "outbound", new_time, OUTBOUND, NOTICE)

    assert (outcome.check_in, outcome.check_out) == (date(2026, 12, check_in), date(2026, 12, 15))
    assert (outcome.nights_lost, outcome.extra_nights, outcome.late_arrival) == (lost, extra, late)
    assert outcome.cost == Decimal(cost)
    assert outcome.cancelled is False


@pytest.mark.parametrize(
    "new_time, check_out, lost, extra, cost",
    [
        (at(16, 18), 16, 0, 1, 600),
        (at(17, 18), 17, 0, 2, 1200),
        (at(14, 18), 14, 1, 0, 600),
        (at(13, 18), 13, 2, 0, 600),
        (at(15, 10), 15, 0, 0, 0),
        (at(16, 2), 15, 0, 0, 0),  # leaves abroad 23:00 on the 15th
    ],
)
def test_return(new_time, check_out, lost, extra, cost):
    outcome = outcome_for_flight(stay(), "return", new_time, BACK, NOTICE)

    assert (outcome.check_in, outcome.check_out) == (date(2026, 12, 10), date(2026, 12, check_out))
    assert (outcome.nights_lost, outcome.extra_nights, outcome.late_arrival) == (lost, extra, False)
    assert outcome.cost == Decimal(cost)


@pytest.mark.parametrize("leg, new_time", [("outbound", at(15, 9)), ("outbound", at(16, 9)), ("return", at(10, 18))])
def test_no_hotel_night_left(leg, new_time):
    assert outcome_for_flight(stay(), leg, new_time, OUTBOUND, NOTICE) is None


@pytest.mark.parametrize(
    "notice, new_time, cost",
    [
        (at(8, 9), at(11, 9), 0),
        (at(10, 23), at(11, 9), 0),  # the deadline day itself is still free
        (at(11, 0, 30), at(11, 9), 600),
        (at(8, 9), at(9, 9), 600),  # free cancellation does not make an extra night free
    ],
)
def test_free_cancellation_is_judged_at_notice_time(notice, new_time, cost):
    assert outcome_for_flight(stay(free=True), "outbound", new_time, OUTBOUND, notice).cost == Decimal(cost)


@pytest.mark.parametrize(
    "leg, free, cancelled, lost, cost",
    [
        ("outbound", False, True, 5, 600),
        ("outbound", True, True, 5, 0),
        ("return", False, False, 0, 0),
    ],
)
def test_refund(leg, free, cancelled, lost, cost):
    outcome = outcome_for_refund(stay(free=free), leg, NOTICE)

    assert (outcome.cancelled, outcome.nights_lost, outcome.cost) == (cancelled, lost, Decimal(cost))


# 2 passengers: assistance 200, cap 4,000 for the booking.
@pytest.mark.parametrize(
    "nightly, new_time, expenses, allowed",
    [
        ("600", at(12, 9), "800", True),
        ("2200", at(12, 9), "2400", True),  # premium, two lost nights: one night
        ("2200", at(9, 9), "2400", True),  # one extra night
        ("2200", at(8, 9), "4600", False),  # two extra nights
        ("1900", at(8, 9), "4000", True),  # exactly 2,000 a passenger
        ("1900.01", at(8, 9), "4000.02", False),
    ],
)
def test_cap(nightly, new_time, expenses, allowed):
    outcome = outcome_for_flight(stay(nightly), "outbound", new_time, OUTBOUND, NOTICE)

    assert repair_expenses(outcome, 2) == Decimal(expenses)
    assert within_cap(outcome, 2) is allowed
