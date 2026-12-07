"""The feed normalizer (FR1): raw data.gov.il rows in, one entry per flight out.

Pure code: no network, no database. One flight = number + direction + scheduled time.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from app.weekly import ISRAEL

CANCELLED = "CANCELLED"  # every row of the flight says cancelled
CONFLICT = "CONFLICT"  # the rows disagree: the traveler is asked to contact Issta
NONE = "NONE"  # no row says cancelled (a delay is only measured here; PR 9 acts on it)

FEED_CANCELED = "CANCELED"  # the feed's own spelling, with one L

# What a merged flight means for the traveler (spec section 3). These are also the stored disruption types.
DELAY_2H = "DELAY_2H"  # a delay of 2h to under 5h: rights message, no offers
DELAY_5H = "DELAY_5H"  # a delay of 5h to under 8h: offers and refund
DELAY_5H_DEPARTED = "DELAY_5H_DEPARTED"  # the same, learned after the new departure time: contact, no offers
EARLY = "EARLY"  # a departure more than 5h earlier: rights message and a contact
TWO_HOURS = 120  # minutes; 2h exactly is a delay of 2h or more
FIVE_HOURS = 300  # minutes; 5h exactly is the 5h band
EIGHT_HOURS = 480  # minutes; 8h exactly counts as a cancellation

AIRLINE_PREFIX = "6H"
NUMBER_SHAPE = re.compile(r"[0-9]{1,4}")


@dataclass(frozen=True)
class FeedFlight:
    flight_number: str  # digits only, as the seed stores it
    direction: str  # D = departs Ben Gurion, A = arrives
    scheduled_time: datetime  # UTC
    verdict: str  # CANCELLED, CONFLICT or NONE
    delay_minutes: int  # largest of the rows; negative = earlier; 0 when no row has a usable time


def flight_number(text: Any) -> str:
    """"6H 890", "6H890" and "890" are all "890". Raises ValueError when it is not a flight number."""
    if not isinstance(text, str):
        raise ValueError("the flight number must be text")
    number = "".join(text.split()).upper().removeprefix(AIRLINE_PREFIX)
    if not NUMBER_SHAPE.fullmatch(number):
        raise ValueError("not a flight number")
    return number


def to_utc(text: Any) -> datetime:
    """A feed time (Israel local, no zone) in UTC. Raises ValueError when it is not such a time.

    The Israel zone is attached with Python's default fold=0, exactly as app/weekly.py does for the seed,
    so a feed flight and a seeded flight get the same moment, also on the two clock change days.
    """
    # "T" is required: fromisoformat reads a date alone as midnight.
    if not isinstance(text, str) or "T" not in text:
        raise ValueError("not a date and time")
    local = datetime.fromisoformat(text)
    if local.tzinfo is not None:
        raise ValueError("the feed time must have no zone")
    try:
        return local.replace(tzinfo=ISRAEL).astimezone(timezone.utc)
    except OverflowError:
        raise ValueError("the time is out of range") from None


def _read_row(row: Any) -> tuple[tuple[str, str, datetime], bool, int | None]:
    """One row as (flight key, says cancelled, delay or None). Raises ValueError for a dirty row."""
    if not isinstance(row, dict):
        raise ValueError("a row must be an object")
    direction, status = row.get("CHAORD"), row.get("CHRMINE")
    if not isinstance(direction, str) or direction.strip().upper() not in ("D", "A"):
        raise ValueError("the direction must be D or A")
    # A row with no status says nothing about cancellation, so it must not count as "not cancelled".
    if not isinstance(status, str) or not status.strip():
        raise ValueError("the status is missing")
    scheduled = to_utc(row.get("CHSTOL"))
    key = (flight_number(row.get("CHFLTN")), direction.strip().upper(), scheduled)
    try:
        # Both times are in UTC, so these are real minutes even across a clock change.
        delay = int((to_utc(row.get("CHPTOL")) - scheduled).total_seconds() // 60)
    except ValueError:
        delay = None  # keep the row: its cancellation status still matters
    return key, status.strip().upper() == FEED_CANCELED, delay


def normalize(rows: list[Any]) -> tuple[list[FeedFlight], int]:
    """Merge the rows of each flight. Returns the flights, oldest first, and how many rows were skipped."""
    groups: dict[tuple[str, str, datetime], list[tuple[bool, int | None]]] = {}
    skipped = 0
    for row in rows:
        try:
            key, cancelled, delay = _read_row(row)
        except ValueError:
            skipped += 1  # one dirty row must not stop the whole feed
            continue
        groups.setdefault(key, []).append((cancelled, delay))

    flights = []
    for (number, direction, scheduled), seen in groups.items():
        says_cancelled = {cancelled for cancelled, _ in seen}
        if len(says_cancelled) > 1:
            verdict = CONFLICT
        else:
            verdict = CANCELLED if True in says_cancelled else NONE
        delay = max((d for _, d in seen if d is not None), default=0)
        flights.append(FeedFlight(number, direction, scheduled, verdict, delay))
    return sorted(flights, key=lambda f: (f.scheduled_time, f.flight_number, f.direction)), skipped


def classify(flight: FeedFlight) -> str | None:
    """The kind of a merged flight, or None when nothing is stored (a delay under 2h, an early departure of 5h or less).

    A conflict and a cancelled status keep their meaning. A delay of 8h or more counts as a cancellation (spec section 3).
    """
    if flight.verdict == CONFLICT:
        return CONFLICT
    if flight.verdict == CANCELLED or flight.delay_minutes >= EIGHT_HOURS:
        return CANCELLED
    if flight.delay_minutes >= FIVE_HOURS:
        return DELAY_5H
    if flight.delay_minutes >= TWO_HOURS:
        return DELAY_2H
    if flight.delay_minutes < -FIVE_HOURS:  # strictly more than 5h early
        return EARLY
    return None


def departed_kind(kind: str, new_time: datetime | None, now: datetime) -> str:
    """"Already departed" means the NEW departure time has passed: a late flight's passengers wait after the old one."""
    if kind == DELAY_5H and new_time <= now:
        return DELAY_5H_DEPARTED
    return kind
