"""The feed normalizer (FR1). Pure code: no database and no network."""

from datetime import date, datetime, time, timezone

import pytest

from app.feed import CANCELLED, CONFLICT, NONE, FeedFlight, flight_number, normalize, to_utc
from app.weekly import WeeklyFlight, WeeklyTable


def utc(*parts) -> datetime:
    return datetime(*parts, tzinfo=timezone.utc)


def row(number="730", direction="D", scheduled="2026-12-08T10:00:00", updated=None, status="ON TIME"):
    """One raw feed row, with the five fields the watcher sends."""
    return {
        "CHFLTN": number,
        "CHAORD": direction,
        "CHSTOL": scheduled,
        "CHPTOL": scheduled if updated is None else updated,
        "CHRMINE": status,
    }


def only(rows) -> FeedFlight:
    flights, skipped = normalize(rows)
    assert skipped == 0
    assert len(flights) == 1
    return flights[0]


# --- flight number ---


@pytest.mark.parametrize("text", ["890", "6H890", "6H 890", " 6h 890 ", "6H  890"])
def test_flight_number_spellings_become_one(text):
    assert flight_number(text) == "890"


def test_flight_number_keeps_leading_zeros():
    # The seed stores the feed's number as it is, so changing it would break the match.
    assert flight_number("081") == "081"


@pytest.mark.parametrize("text", ["", "   ", "6H", "ABC", "12345", "8 9x0", None, 890])
def test_flight_number_refuses_garbage(text):
    with pytest.raises(ValueError):
        flight_number(text)


# --- Israel time to UTC ---


def test_winter_time_is_two_hours_ahead():
    assert to_utc("2026-12-08T10:00:00") == utc(2026, 12, 8, 8, 0)


def test_summer_time_is_three_hours_ahead():
    assert to_utc("2027-07-01T10:00:00") == utc(2027, 7, 1, 7, 0)


def test_skipped_hour_uses_the_offset_before_the_change():
    # 26-03-2027: the clock jumps from 02:00 to 03:00, so 02:30 never happens.
    assert to_utc("2027-03-26T02:30:00") == utc(2027, 3, 26, 0, 30)


def test_repeated_hour_means_its_first_occurrence():
    # 31-10-2027: the clock goes from 02:00 back to 01:00, so 01:30 happens twice.
    assert to_utc("2027-10-31T01:30:00") == utc(2027, 10, 30, 22, 30)


@pytest.mark.parametrize("day", [date(2027, 3, 26), date(2027, 10, 31)])
@pytest.mark.parametrize("clock", [time(1, 30), time(2, 30), time(12, 0)])
def test_matches_the_seeded_time_on_clock_change_days(day, clock):
    weekly = WeeklyTable({(day.weekday(), "D"): [WeeklyFlight("730", "D", "BUD", clock)]})
    seeded = weekly.flights_on(day, "D")[0].scheduled_time

    assert to_utc(f"{day}T{clock}") == seeded.astimezone(timezone.utc)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "soon",
        "2026-12-08",  # a date alone would silently mean midnight
        "2026-12-08T10:00:00Z",  # the feed sends no zone; one with a zone is not understood
        "2026-12-08T10:00:00+02:00",
        "2026-13-08T10:00:00",
        "0001-01-01T00:00:00",  # falls before the first possible UTC moment
        None,
        20261208,
    ],
)
def test_to_utc_refuses_garbage(text):
    with pytest.raises(ValueError):
        to_utc(text)


# --- one flight from one row ---


def test_a_raw_row_becomes_a_flight():
    assert only([row()]) == FeedFlight("730", "D", utc(2026, 12, 8, 8, 0), NONE, 0)


def test_canceled_with_one_l_is_a_cancellation():
    assert only([row(status="CANCELED")]).verdict == CANCELLED


def test_status_and_direction_ignore_case_and_spaces():
    flight = only([row(direction=" a ", status=" canceled ")])

    assert (flight.direction, flight.verdict) == ("A", CANCELLED)


@pytest.mark.parametrize(
    "status", ["ON TIME", "NOT FINAL", "LANDED", "DEPARTED", "FINAL", "LANDING", "DELAYED"]
)
def test_every_other_status_seen_on_the_feed_is_not_a_cancellation(status):
    assert only([row(status=status)]).verdict == NONE


def test_unknown_extra_fields_are_ignored():
    assert only([row() | {"_id": 7, "CHOPER": "6H"}]).flight_number == "730"


# --- delay ---


def test_delay_is_the_updated_time_minus_the_scheduled_time():
    assert only([row(updated="2026-12-08T12:15:00")]).delay_minutes == 135


def test_early_departure_is_a_negative_delay():
    assert only([row(updated="2026-12-08T09:30:00")]).delay_minutes == -30


def test_delay_counts_real_minutes_across_the_clock_change():
    # 01:00 to 04:00 on the wall clock is only 2 hours when 02:00 to 03:00 is skipped.
    flight = only([row(scheduled="2027-03-26T01:00:00", updated="2027-03-26T04:00:00")])

    assert flight.delay_minutes == 120


@pytest.mark.parametrize("updated", ["", "soon", None])
def test_a_bad_updated_time_keeps_the_row(updated):
    # The cancellation must not be lost because the other time is dirty.
    flight = only([row(status="CANCELED") | {"CHPTOL": updated}])

    assert (flight.verdict, flight.delay_minutes) == (CANCELLED, 0)


def test_a_missing_updated_time_keeps_the_row():
    raw = row()
    del raw["CHPTOL"]

    assert only([raw]).delay_minutes == 0


# --- merging rows of one flight ---


def test_rows_with_different_spellings_merge():
    flight = only([row(number="6H890"), row(number="6H 890"), row(number="890")])

    assert flight.flight_number == "890"


def test_all_rows_cancelled_is_a_cancellation():
    assert only([row(status="CANCELED"), row(status="CANCELED")]).verdict == CANCELLED


@pytest.mark.parametrize("statuses", [["CANCELED", "ON TIME"], ["ON TIME", "CANCELED"]])
def test_rows_that_disagree_on_cancellation_are_a_conflict(statuses):
    assert only([row(status=s) for s in statuses]).verdict == CONFLICT


@pytest.mark.parametrize("order", [1, -1])
def test_the_largest_delay_wins(order):
    rows = [row(updated="2026-12-08T10:30:00"), row(updated="2026-12-08T13:00:00")][::order]

    assert only(rows).delay_minutes == 180


def test_a_known_early_time_is_not_hidden_by_a_row_without_a_time():
    rows = [row(updated="2026-12-08T09:00:00"), row(updated="")]

    assert only(rows).delay_minutes == -60


@pytest.mark.parametrize(
    "other",
    [
        row(number="731"),
        row(direction="A"),
        row(scheduled="2026-12-08T22:00:00"),  # same number and date, another time: another flight
    ],
)
def test_different_flights_do_not_merge(other):
    flights, _ = normalize([row(status="CANCELED"), other])

    assert [f.verdict for f in flights].count(CANCELLED) == 1
    assert len(flights) == 2


def test_flights_come_out_sorted_whatever_the_input_order():
    late, early = row(number="100", scheduled="2026-12-09T10:00:00"), row(number="200")

    assert [f.flight_number for f in normalize([late, early])[0]] == ["200", "100"]


# --- dirty rows ---


@pytest.mark.parametrize(
    "bad",
    [
        row() | {"CHFLTN": ""},
        row() | {"CHFLTN": None},
        row() | {"CHAORD": "X"},
        row() | {"CHAORD": None},
        row() | {"CHSTOL": ""},
        row() | {"CHSTOL": None},
        row() | {"CHRMINE": ""},
        row() | {"CHRMINE": None},
        {},
        None,
        "730",
        ["730"],
    ],
)
def test_a_dirty_row_is_skipped_and_counted(bad):
    flights, skipped = normalize([bad, row(number="731")])

    assert skipped == 1
    assert [f.flight_number for f in flights] == ["731"]


def test_a_dirty_row_does_not_create_a_conflict():
    flights, skipped = normalize([row(status="CANCELED"), row() | {"CHRMINE": None}])

    assert (flights[0].verdict, skipped) == (CANCELLED, 1)


def test_an_empty_feed_gives_nothing():
    assert normalize([]) == ([], 0)
