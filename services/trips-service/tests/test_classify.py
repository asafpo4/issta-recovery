"""PR 9.1: what a merged feed flight means. Pure code: no database, no network."""

from datetime import datetime, timezone

import pytest

from app.feed import CANCELLED, CONFLICT, DELAY_2H, DELAY_5H, EARLY, NONE, FeedFlight, classify

WHEN = datetime(2026, 12, 8, 13, 30, tzinfo=timezone.utc)


def flight(verdict=NONE, delay=0):
    return FeedFlight("123", "D", WHEN, verdict, delay)


@pytest.mark.parametrize(
    "delay, kind",
    [
        (119, None),  # under 2h: nothing is stored
        (120, DELAY_2H),  # 2h exactly is a delay of 2h or more
        (299, DELAY_2H),
        (300, DELAY_5H),  # 5h exactly is the 5h band
        (479, DELAY_5H),
        (480, CANCELLED),  # 8h exactly counts as a cancellation (spec section 3)
        (900, CANCELLED),
    ],
)
def test_delays_by_band(delay, kind):
    assert classify(flight(delay=delay)) == kind


@pytest.mark.parametrize(
    "delay, kind",
    [
        (0, None),
        (-300, None),  # exactly 5h early is not "more than 5h"
        (-301, EARLY),
        (-600, EARLY),
    ],
)
def test_early_departure_is_more_than_five_hours(delay, kind):
    assert classify(flight(delay=delay)) == kind


def test_a_cancelled_status_is_a_cancellation_whatever_the_delay():
    assert classify(flight(CANCELLED, delay=0)) == CANCELLED


def test_a_conflict_stays_a_conflict_whatever_the_delay():
    assert classify(flight(CONFLICT, delay=200)) == CONFLICT
