from datetime import datetime, timedelta, timezone

import pytest

from app.candidates import CANDIDATE_WINDOW, MIN_TIME_FROM_NOW, candidate_window, find_candidates
from helpers import CANCELLED_TIME, cancelled_flight, seat_block

UTC = timezone.utc
SECOND = timedelta(seconds=1)
# "now" is far before the cancelled flight, so the 4h rule does not matter in the window tests.
NOW = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)


def keep(blocks, passengers=1, flight=None, now=NOW):
    return find_candidates(flight or cancelled_flight(), passengers, blocks, now)


def test_constants():
    assert CANDIDATE_WINDOW == timedelta(hours=48)  # spec line 61
    assert MIN_TIME_FROM_NOW == timedelta(hours=4)  # spec line 61


def test_a_normal_block_is_a_candidate():
    block = seat_block()

    assert keep([block]) == [block]


def test_empty_list_gives_empty_list():
    assert keep([]) == []


# Within 48 hours of the cancelled flight, inclusive at both ends
@pytest.mark.parametrize(
    "offset,kept",
    [
        (timedelta(hours=48), True),  # exactly 48h after
        (timedelta(hours=48) + SECOND, False),
        (-timedelta(hours=48), True),  # exactly 48h before
        (-timedelta(hours=48) - SECOND, False),
        (timedelta(0), True),  # same time, another flight number
    ],
)
def test_the_48_hour_window(offset, kept):
    block = seat_block(when=CANCELLED_TIME + offset)

    assert (keep([block]) == [block]) is kept


# 4 hours or more from now, inclusive. The cancelled flight is 10h from now here, so 4h from now is inside the window.
@pytest.mark.parametrize(
    "from_now,kept",
    [
        (timedelta(hours=4), True),  # exactly now + 4h
        (timedelta(hours=4) - SECOND, False),
        (timedelta(hours=4) + SECOND, True),
        (timedelta(hours=1), False),
        (-timedelta(hours=3), False),  # already departed
    ],
)
def test_four_hours_from_now(from_now, kept):
    now = NOW
    flight = cancelled_flight(when=now + timedelta(hours=10))
    block = seat_block(when=now + from_now)

    assert (keep([block], flight=flight, now=now) == [block]) is kept


# A free seat for the whole booking. A booking is never split.
@pytest.mark.parametrize(
    "free,passengers,kept",
    [
        (2, 2, True),  # free = passengers
        (1, 2, False),  # free = passengers - 1
        (1, 1, True),
        (0, 1, False),
        (5, 2, True),
    ],
)
def test_free_seats_for_the_whole_booking(free, passengers, kept):
    block = seat_block(free=free)

    assert (keep([block], passengers=passengers) == [block]) is kept


def test_cancelled_block_is_skipped_even_if_it_shows_free_seats():
    assert keep([seat_block(cancelled=True, free=15)]) == []


def test_cancelled_block_with_free_zero_is_skipped():
    assert keep([seat_block(cancelled=True, free=0)]) == []


def test_the_cancelled_flight_itself_is_not_a_candidate():
    own = seat_block(number="6H100", when=CANCELLED_TIME)

    assert keep([own]) == []


def test_same_flight_number_at_another_time_is_a_different_flight():
    # A flight is identified by number, direction and scheduled time, never by number and date.
    later = seat_block(number="6H100", when=CANCELLED_TIME + timedelta(hours=24))

    assert keep([later]) == [later]


def test_other_direction_is_skipped():
    assert keep([seat_block(direction="A")]) == []


def test_other_airport_is_skipped():
    assert keep([seat_block(airport="BER")]) == []


def test_arrival_flight_is_matched_with_arrival_flights():
    flight = cancelled_flight(direction="A")
    same = seat_block(direction="A")

    assert keep([same, seat_block(direction="D")], flight=flight) == [same]


def test_order_is_time_then_flight_number():
    c = seat_block(number="B2", when=CANCELLED_TIME + timedelta(hours=9))
    a = seat_block(number="Z9", when=CANCELLED_TIME + timedelta(hours=3))
    b = seat_block(number="A1", when=CANCELLED_TIME + timedelta(hours=9))
    d = seat_block(number="M5", when=CANCELLED_TIME - timedelta(hours=5))

    assert [x.flight_number for x in keep([c, a, b, d])] == ["M5", "Z9", "A1", "B2"]


def test_input_is_not_changed_and_a_new_list_is_returned():
    blocks = [seat_block(number="B"), seat_block(number="A", cancelled=True)]
    before = list(blocks)

    result = keep(blocks)

    assert blocks == before
    assert result is not blocks


def test_the_same_inputs_give_the_same_answer():
    blocks = [seat_block(number=n) for n in ("C", "A", "B")]

    assert keep(blocks) == keep(list(reversed(blocks)))


@pytest.mark.parametrize(
    "bad_now",
    [datetime(2026, 12, 1, 0, 0), datetime(2026, 12, 1, 2, 0, tzinfo=timezone(timedelta(hours=2)))],
    ids=["naive", "plus-2h"],
)
def test_now_must_be_utc(bad_now):
    with pytest.raises(ValueError):
        keep([seat_block()], now=bad_now)


@pytest.mark.parametrize("bad", [0, -1, 1.5, True, "2", None])
def test_bad_passenger_count_is_refused(bad):
    with pytest.raises(ValueError):
        keep([seat_block()], passengers=bad)


# The window to ask suppliers-sim for: never wider than the filter
def test_window_is_48h_around_the_flight_when_now_is_early():
    start, end = candidate_window(cancelled_flight(), NOW)

    assert (start, end) == (CANCELLED_TIME - timedelta(hours=48), CANCELLED_TIME + timedelta(hours=48))


def test_window_starts_at_now_plus_4h_when_that_is_later():
    now = CANCELLED_TIME - timedelta(hours=10)

    start, end = candidate_window(cancelled_flight(), now)

    assert start == now + timedelta(hours=4)
    assert end == CANCELLED_TIME + timedelta(hours=48)


def test_window_is_none_when_nothing_can_fit():
    now = CANCELLED_TIME + timedelta(hours=48)  # now + 4h is after the end of the window

    assert candidate_window(cancelled_flight(), now) is None


def test_window_edge_now_plus_4h_equals_the_end():
    now = CANCELLED_TIME + timedelta(hours=44)  # start == end: one instant is still a window

    start, end = candidate_window(cancelled_flight(), now)

    assert start == end


def test_window_needs_a_utc_now():
    with pytest.raises(ValueError):
        candidate_window(cancelled_flight(), datetime(2026, 12, 1))
