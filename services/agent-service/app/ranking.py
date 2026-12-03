"""Ranking of the candidate alternatives for one cancelled flight. Pure code: no network, no database,
no model, no clock.

Spec line 61: "Ranked: no compensation owed, then same day, then the rest."
Three groups, in this order:
  1. exempt: the alternative fits the window of the notice band, so no compensation is owed;
  2. same day: not exempt, but on the same Israel calendar day as the cancelled flight;
  3. the rest.
Inside a group the smaller absolute departure shift comes first, then the earlier scheduled time,
then the flight number in ascending order.

Not here: half compensation (section 6(b), PR 9), allocation (4.6), holds (4.7). The list is never cut.
"""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from app.jobs import Flight
from app.rules.cancellation import ISRAEL_TZ, AlternativeWindow, CancellationAmounts
from app.suppliers import SeatBlock


@dataclass(frozen=True)
class RankedCandidate:
    block: SeatBlock
    compensation_amount: Decimal  # NIS: 0 if exempt, else the case's full compensation amount
    exempt: bool
    same_day: bool  # the date in Israel equals the cancelled flight's date (also for exempt ones)
    departure_shift: timedelta  # block.scheduled_time - cancelled.scheduled_time; negative = earlier


def departure_shift(cancelled: Flight, block: SeatBlock) -> timedelta:
    """How much later (positive) or earlier (negative) the block leaves than the cancelled flight."""
    return block.scheduled_time - cancelled.scheduled_time


def is_exempt(shift: timedelta, window: AlternativeWindow | None) -> bool:
    """True when the alternative fits the window of the notice band.

    window None (band 14 days or more) means no condition: always exempt.
    Otherwise the window is inclusive at both ends: an alternative may leave at most
    window.max_earlier_departure EARLIER and land at most window.max_later_arrival LATER.

    Assumption (spec assumption 3, line 18): the flight duration is fixed, so the arrival delay
    equals the departure delay. The job has no landing time, so the landing check uses the shift.
    """
    if window is None:
        return True
    return -window.max_earlier_departure <= shift <= window.max_later_arrival


def is_same_day(cancelled: Flight, block: SeatBlock) -> bool:
    """True when both scheduled times fall on the same date in Israel. The day starts at Israel
    midnight (22:00Z in winter, 21:00Z in summer), not at UTC midnight."""
    cancelled_day = cancelled.scheduled_time.astimezone(ISRAEL_TZ).date()
    block_day = block.scheduled_time.astimezone(ISRAEL_TZ).date()
    return cancelled_day == block_day


def _group(candidate: RankedCandidate) -> int:
    # 1 = exempt, 2 = not exempt and same day, 3 = the rest.
    if candidate.exempt:
        return 1
    if candidate.same_day:
        return 2
    return 3


def _sort_key(candidate: RankedCandidate):
    return (
        _group(candidate),
        abs(candidate.departure_shift),
        candidate.block.scheduled_time,
        candidate.block.flight_number,
    )


def rank_candidates(
    cancelled: Flight, candidates: list[SeatBlock], amounts: CancellationAmounts
) -> list[RankedCandidate]:
    """All the candidates, best first. Returns a NEW list; the input list is not changed.

    The rules of 4.4 are not checked again here: the input is already filtered.
    """
    ranked = []
    for block in candidates:
        shift = departure_shift(cancelled, block)
        exempt = is_exempt(shift, amounts.alternative_window)
        ranked.append(
            RankedCandidate(
                block=block,
                compensation_amount=Decimal(0) if exempt else amounts.compensation_amount,
                exempt=exempt,
                same_day=is_same_day(cancelled, block),
                departure_shift=shift,
            )
        )
    # sorted() builds a new list and leaves "ranked" as it is.
    return sorted(ranked, key=_sort_key)
