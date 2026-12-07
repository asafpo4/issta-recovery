"""What a replacement flight or a refund does to the hotel, and what it costs Issta. Pure code: no network,
no database, no clock.

The rules:
  - dropped nights (a later arrival, an earlier flight home, a cancelled stay) cost 0 while cancellation is
    still free, else ONE night, however many are dropped;
  - an extra night costs the nightly price;
  - repair expenses = that hotel cost + assistance. A replacement flight is offered only if they are at most
    2,000 NIS per passenger. The refund is never capped.

trips-service app/hotel.py computes the dates of a stay the same way: both are tested on the same cases.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from app.jobs import HotelStay
from app.rules.cancellation import ISRAEL_TZ

FLIGHT_DURATION = timedelta(hours=3)  # assumption: every flight takes 3 hours
NIGHT_ENDS = timedelta(hours=6)  # assumption: an arrival before 06:00 belongs to the night before
ASSISTANCE_PER_PASSENGER = Decimal(100)  # food and transport, for each replacement flight
CAP_PER_PASSENGER = Decimal(2000)


@dataclass(frozen=True)
class HotelOutcome:
    check_in: date
    check_out: date
    late_arrival: bool  # the hotel must be told the guest arrives later
    cancelled: bool
    nights_lost: int  # paid nights that will not be used
    extra_nights: int
    cost: Decimal  # to Issta: the penalty and the extra nights, without assistance


def arrival_night(departure: datetime) -> date:
    """The first hotel night of an outbound flight that leaves Ben Gurion at this time."""
    return (departure + FLIGHT_DURATION - NIGHT_ENDS).astimezone(ISRAEL_TZ).date()


def departure_day(arrival: datetime) -> date:
    """The check-out day of a return flight that lands at Ben Gurion at this time."""
    return (arrival - FLIGHT_DURATION).astimezone(ISRAEL_TZ).date()


def stay_dates(outbound_time: datetime, return_time: datetime) -> tuple[date, date]:
    check_in = arrival_night(outbound_time)
    return check_in, max(departure_day(return_time), check_in + timedelta(days=1))


def _penalty(stay: HotelStay, nights_lost: int, at: datetime) -> Decimal:
    free = at.astimezone(ISRAEL_TZ).date() <= stay.free_cancel_until
    return stay.nightly_price if nights_lost and not free else Decimal(0)


def outcome_for_flight(
    stay: HotelStay, leg: str, new_time: datetime, scheduled_time: datetime, at: datetime
) -> HotelOutcome | None:
    """The hotel if this booking takes a flight at new_time instead of scheduled_time. at = the notice time.
    None: no hotel night would be left."""
    check_in, check_out = stay.check_in, stay.check_out
    if leg == "outbound":
        check_in = arrival_night(new_time)
        lost, extra = (check_in - stay.check_in).days, (stay.check_in - check_in).days
    else:
        check_out = departure_day(new_time)
        lost, extra = (stay.check_out - check_out).days, (check_out - stay.check_out).days
    if check_out <= check_in:
        return None
    lost, extra = max(lost, 0), max(extra, 0)
    return HotelOutcome(
        check_in=check_in,
        check_out=check_out,
        late_arrival=leg == "outbound" and new_time > scheduled_time,
        cancelled=False,
        nights_lost=lost,
        extra_nights=extra,
        cost=_penalty(stay, lost, at) + stay.nightly_price * extra,
    )


def outcome_for_refund(stay: HotelStay, leg: str, at: datetime) -> HotelOutcome:
    """A refund before the trip cancels the stay. A refund of the return flight leaves the hotel as it is."""
    cancelled = leg == "outbound"
    lost = (stay.check_out - stay.check_in).days if cancelled else 0
    return HotelOutcome(
        check_in=stay.check_in,
        check_out=stay.check_out,
        late_arrival=False,
        cancelled=cancelled,
        nights_lost=lost,
        extra_nights=0,
        cost=_penalty(stay, lost, at),
    )


def repair_expenses(outcome: HotelOutcome, passengers: int) -> Decimal:
    return outcome.cost + ASSISTANCE_PER_PASSENGER * passengers


def within_cap(outcome: HotelOutcome, passengers: int) -> bool:
    return repair_expenses(outcome, passengers) <= CAP_PER_PASSENGER * passengers
