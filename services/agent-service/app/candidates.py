"""Candidate alternative flights for one cancelled flight and one case. No model.

Spec line 61: "Candidates: same airport, within 48h, 4h+ from now, free Issta seat."
Two separate parts: fetch_nearby_blocks asks suppliers-sim (once per flight), and find_candidates is the
pure filter (once per case). Ranking is 4.5, allocation 4.6, holds 4.7: none of them is here.

The list is never cut: when a hold fails (4.7) the next candidate is taken (spec line 94).
"""

from datetime import datetime, timedelta

import httpx2

from app.jobs import Flight
from app.rules.cancellation import check_utc
from app.suppliers import SeatBlock, search_seat_blocks

CANDIDATE_WINDOW = timedelta(hours=48)  # spec line 61, "within 48h" before or after; inclusive: decision of the user, 4.4
MIN_TIME_FROM_NOW = timedelta(hours=4)  # spec line 61, "4h+ from now"; inclusive: decision of the user, 4.4


def candidate_window(cancelled: Flight, now: datetime) -> tuple[datetime, datetime] | None:
    """The times to ask suppliers-sim for, or None when no flight can fit. Never wider than the filter."""
    check_utc(now, "now")
    start = max(cancelled.scheduled_time - CANDIDATE_WINDOW, now + MIN_TIME_FROM_NOW)
    end = cancelled.scheduled_time + CANDIDATE_WINDOW
    return (start, end) if start <= end else None


def fetch_nearby_blocks(client: httpx2.Client, cancelled: Flight, now: datetime) -> list[SeatBlock]:
    """One request for the whole flight. Raises SupplierError if suppliers-sim fails."""
    window = candidate_window(cancelled, now)
    if window is None:
        return []
    return search_seat_blocks(client, cancelled.airport_code, cancelled.direction, *window)


def find_candidates(
    cancelled: Flight, passenger_count: int, seat_blocks: list[SeatBlock], now: datetime
) -> list[SeatBlock]:
    """The blocks that pass every rule, oldest first. A new list: the input is not changed."""
    check_utc(now, "now")
    if isinstance(passenger_count, bool) or not isinstance(passenger_count, int) or passenger_count < 1:
        raise ValueError("passenger_count must be a whole number, 1 or more")

    earliest = now + MIN_TIME_FROM_NOW

    def is_candidate(block: SeatBlock) -> bool:
        same_flight = (
            block.flight_number == cancelled.flight_number
            and block.direction == cancelled.direction
            and block.scheduled_time == cancelled.scheduled_time
        )
        return (
            block.airport_code == cancelled.airport_code  # "same airport" (decision of the user, 4.4) ...
            and block.direction == cancelled.direction  # ... and the same direction
            and not same_flight  # the cancelled flight is not an alternative to itself
            and abs(block.scheduled_time - cancelled.scheduled_time) <= CANDIDATE_WINDOW
            and block.scheduled_time >= earliest
            and not block.cancelled  # "skip cancelled blocks" (decision of the user, 4.4)
            and block.free >= passenger_count  # a booking is never split; free is 0 for a cancelled block
        )

    return sorted((b for b in seat_blocks if is_candidate(b)), key=lambda b: (b.scheduled_time, b.flight_number))
