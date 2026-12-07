"""Refund and compensation for a CANCELLED flight. Pure code: no network, no database, no model.

Refund: the table amount x passengers. The table amount is the price of the WHOLE ticket per
passenger (spec line 20: "covers the whole ticket"; law, Schedule 3, package tour ticket price: only
the distance column is "one way"). There is no leg input here. The leg factor is applied in step 4.8,
where the job's leg is known: law 3(b)(2) refunds the full amount for a cause in the outbound flight
(factor 1) and half for a cause in the return flight (factor 1/2; spec line 31: "half the ticket").

Compensation, by notice time: the full amount for the two lower bands is what is owed IF NO
QUALIFYING ALTERNATIVE IS OFFERED. Each band carries the window an alternative must fit to exempt
it, as data. The check of an alternative against its window is not here: it comes in 4.5.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from zoneinfo import ZoneInfo

from app.rules.amounts import AmountsTable

# Spec line 61: "exemptions (14/7 days, ...)". Inclusive: exactly 14 days is exempt, exactly 7 is NOTICE_7_TO_14
# (decision of the user, 4.2). The exact timedelta is compared, not calendar days.
NOTICE_14_DAYS = timedelta(days=14)
NOTICE_7_DAYS = timedelta(days=7)

# The year of the amounts row: the year of the flight's scheduled time in Israel time.
# Project decision (4.2); spec assumption 4 says all times are Israel time. The law text was not checked.
ISRAEL_TZ = ZoneInfo("Asia/Jerusalem")


class NoticeBand(str, Enum):
    NOTICE_14_OR_MORE = "NOTICE_14_OR_MORE"
    NOTICE_7_TO_14 = "NOTICE_7_TO_14"
    NOTICE_UNDER_7 = "NOTICE_UNDER_7"


@dataclass(frozen=True)
class AlternativeWindow:
    """An alternative exempts the compensation if it fits: it departs at most this much EARLIER and
    lands at most this much LATER than the original flight."""

    max_earlier_departure: timedelta
    max_later_arrival: timedelta


# Law section 6(c), from the mentor's law notes (not from the spec; the user will verify them).
ALTERNATIVE_WINDOWS: dict[NoticeBand, AlternativeWindow | None] = {
    NoticeBand.NOTICE_14_OR_MORE: None,  # always exempt, no condition (section 6(c), mentor's notes)
    NoticeBand.NOTICE_7_TO_14: AlternativeWindow(timedelta(hours=2), timedelta(hours=4)),  # 6(c), mentor's notes
    NoticeBand.NOTICE_UNDER_7: AlternativeWindow(timedelta(hours=1), timedelta(hours=2)),  # 6(c), mentor's notes
}


# Law section 6(b): an alternative that is not exempt gets HALF when it lands at most this much late,
# by distance tier (up to 2,000 km / 4,500 km / longer). Arrival delay = departure delay (assumption 3).
HALF_MAX_LATE: dict[int, timedelta] = {1: timedelta(hours=2), 2: timedelta(hours=3), 3: timedelta(hours=4)}


@dataclass(frozen=True)
class CancellationAmounts:
    refund_amount: Decimal  # table refund x passengers: the WHOLE ticket, before the leg factor (4.8)
    compensation_amount: Decimal  # owed if no qualifying alternative is offered; 0 for NOTICE_14_OR_MORE
    notice_band: NoticeBand
    alternative_window: AlternativeWindow | None  # what an alternative must fit (4.5); None = no condition
    amounts_year: int  # the row of amounts.csv that was used
    half_max_late: timedelta | None = None  # 6(b); None = never halved (a delay)


def check_utc(value: datetime, name: str) -> None:
    # utcoffset() is None for a naive time. Only offset 0 (Z or +00:00) passes, like the job format.
    offset = value.utcoffset() if isinstance(value, datetime) else None
    if offset != timedelta(0):
        raise ValueError(f"{name} must be a UTC datetime")


def notice_band(notice_at: datetime, scheduled_time: datetime) -> NoticeBand:
    """The band of the notice given before the flight. A notice after departure is NOTICE_UNDER_7."""
    check_utc(notice_at, "notice_at")
    check_utc(scheduled_time, "scheduled_time")
    notice = scheduled_time - notice_at
    if notice >= NOTICE_14_DAYS:
        return NoticeBand.NOTICE_14_OR_MORE
    if notice >= NOTICE_7_DAYS:
        return NoticeBand.NOTICE_7_TO_14
    return NoticeBand.NOTICE_UNDER_7


def cancellation_amounts(
    passengers: int, tier: int, notice_at: datetime, scheduled_time: datetime, table: AmountsTable
) -> CancellationAmounts:
    """The refund and the compensation, as two separate values (the offer rows keep them separate).

    Raises ValueError for a bad passenger count or a time that is not UTC, and AmountsNotFound
    when the table has no row for the flight's year and tier (no fallback to another year).
    """
    if isinstance(passengers, bool) or not isinstance(passengers, int) or passengers < 1:
        raise ValueError("passengers must be a whole number, 1 or more")
    band = notice_band(notice_at, scheduled_time)
    year = scheduled_time.astimezone(ISRAEL_TZ).year
    per_passenger = table.get(year, tier)
    owed = band != NoticeBand.NOTICE_14_OR_MORE
    return CancellationAmounts(
        refund_amount=per_passenger.refund * passengers,
        compensation_amount=per_passenger.compensation * passengers if owed else Decimal(0),
        notice_band=band,
        alternative_window=ALTERNATIVE_WINDOWS[band],
        amounts_year=year,
        half_max_late=HALF_MAX_LATE[tier],
    )
