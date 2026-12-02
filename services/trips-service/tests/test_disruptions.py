"""Tests for app/disruptions.py: one disruption per flight, stored with the database deciding."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest

from app.disruptions import record_disruption
from tests.helpers import add_flight_with_booking, add_flight_without_booking, count_rows, new_connection

FLIGHT_TIME = datetime(2026, 12, 8, 13, 30, tzinfo=timezone.utc)
FIRST_NOTICE = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
LATER_NOTICE = datetime(2026, 12, 2, 11, 0, tzinfo=timezone.utc)


def notice(**changes) -> dict:
    values = {
        "flight_number": "6H123",
        "direction": "D",
        "scheduled_time": FLIGHT_TIME,
        "notice_at": FIRST_NOTICE,
    }
    values.update(changes)
    return values


def test_first_notice_on_a_flight_with_a_booking_is_accepted(db):
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)

    assert record_disruption(db, **notice()).answer == "accepted"

    row = db.execute("SELECT type, source, notice_at, job_sent_at FROM disruption").fetchall()
    assert len(row) == 1
    type_, source, notice_at, job_sent_at = row[0]
    assert (type_, source) == ("CANCELLED", "AIRLINE_WEBHOOK")
    assert notice_at == FIRST_NOTICE
    assert job_sent_at is None


def test_second_notice_for_the_same_flight_is_a_duplicate_and_keeps_the_first(db):
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)
    record_disruption(db, **notice())

    assert record_disruption(db, **notice(notice_at=LATER_NOTICE)).answer == "duplicate"

    rows = db.execute("SELECT notice_at FROM disruption").fetchall()
    assert rows == [(FIRST_NOTICE,)]


def test_flight_without_bookings_is_ignored_and_no_row_is_written(db):
    add_flight_without_booking(db, scheduled_time=FLIGHT_TIME)

    assert record_disruption(db, **notice()).answer == "ignored"
    assert count_rows(db, "disruption") == 0


def test_unknown_flight_is_ignored_and_no_row_is_written(db):
    assert record_disruption(db, **notice()).answer == "ignored"
    assert count_rows(db, "disruption") == 0


def test_flight_whose_only_booking_is_not_active_is_ignored(db):
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME, booking_status="CANCELLED")

    assert record_disruption(db, **notice()).answer == "ignored"
    assert count_rows(db, "disruption") == 0


def test_return_flight_with_a_booking_is_accepted(db):
    # An arrival (A) flight is found through the return leg of a booking.
    add_flight_with_booking(db, direction="A", leg="return", scheduled_time=FLIGHT_TIME)

    assert record_disruption(db, **notice(direction="A")).answer == "accepted"


def test_row_is_committed_when_the_function_returns(db, database_url, test_schema):
    # A second connection reads the row right after the call, with no commit from the test.
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)

    record_disruption(db, **notice())

    with new_connection(database_url, test_schema) as other:
        assert count_rows(other, "disruption") == 1


def test_refuses_to_run_inside_an_open_transaction(db):
    # If the caller has an open transaction, a commit here would not commit anything.
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)
    db.execute("SELECT 1")  # opens a transaction and leaves it open

    with pytest.raises(RuntimeError):
        record_disruption(db, **notice())
    db.rollback()


def test_two_threads_with_the_same_webhook_give_one_accepted_one_duplicate(db, database_url, test_schema):
    add_flight_with_booking(db, scheduled_time=FLIGHT_TIME)
    barrier = threading.Barrier(2)

    def send() -> str:
        with new_connection(database_url, test_schema) as conn:
            barrier.wait()  # both threads start the call at the same moment
            return record_disruption(conn, **notice()).answer

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(future.result() for future in [pool.submit(send), pool.submit(send)])

    assert results == ["accepted", "duplicate"]
    assert count_rows(db, "disruption") == 1
