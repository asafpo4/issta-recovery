"""Tests for app/cases.py: one case per affected booking, opened in the same transaction as the disruption."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from app.disruptions import record_disruption
from app.seed import sold_per_flight
from tests.helpers import (
    add_booking_on_flight,
    add_flight_with_booking,
    add_segment,
    count_rows,
    new_connection,
)

FLIGHT_OUT = datetime(2026, 12, 8, 13, 30, tzinfo=timezone.utc)
FLIGHT_BACK = datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc)
NOTICE = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)


def cancel(conn, flight_number="6H123", direction="D", scheduled_time=FLIGHT_OUT) -> str:
    return record_disruption(
        conn,
        flight_number=flight_number,
        direction=direction,
        scheduled_time=scheduled_time,
        notice_at=NOTICE,
    ).answer


def case_statuses(conn) -> dict[tuple[str, int], str]:
    # (flight_number of the disruption, booking_id) -> case status. Commits: the connection stays idle.
    rows = conn.execute(
        """
        SELECT f.flight_number, c.booking_id, c.status
        FROM case_ c
        JOIN disruption d ON d.id = c.disruption_id
        JOIN flight f ON f.id = d.flight_id
        """
    ).fetchall()
    conn.commit()
    return {(flight_number, booking_id): status for flight_number, booking_id, status in rows}


def booking_of_flight(conn, flight_id: int) -> int:
    # The booking of the first segment on a flight. Commits, so the connection is idle for the next call.
    booking_id = conn.execute("SELECT booking_id FROM segment WHERE flight_id = %s", (flight_id,)).fetchone()[0]
    conn.commit()
    return booking_id


def segment_status(conn) -> dict[tuple[int, int], str]:
    # (booking_id, flight_id) -> segment status. Commits: the connection stays idle.
    rows = conn.execute("SELECT booking_id, flight_id, status FROM segment").fetchall()
    conn.commit()
    return {(booking_id, flight_id): status for booking_id, flight_id, status in rows}


def test_flight_with_three_active_bookings_gives_three_open_cases_without_token(db):
    flight_id = add_flight_with_booking(db, scheduled_time=FLIGHT_OUT)
    add_booking_on_flight(db, flight_id=flight_id)
    add_booking_on_flight(db, flight_id=flight_id)

    assert cancel(db) == "accepted"

    assert count_rows(db, "case_") == 3
    rows = db.execute("SELECT status, token, token_expires_at FROM case_").fetchall()
    assert rows == [("OPEN", None, None)] * 3


def test_cancelled_booking_on_the_flight_gets_no_case(db):
    flight_id = add_flight_with_booking(db, scheduled_time=FLIGHT_OUT)
    add_booking_on_flight(db, flight_id=flight_id, booking_status="CANCELLED")

    cancel(db)

    assert count_rows(db, "case_") == 1


def test_duplicate_webhook_opens_no_more_cases(db):
    flight_id = add_flight_with_booking(db, scheduled_time=FLIGHT_OUT)
    add_booking_on_flight(db, flight_id=flight_id)
    cancel(db)

    assert cancel(db) == "duplicate"

    assert count_rows(db, "case_") == 2


def test_booking_whose_return_leg_is_the_flight_gets_a_case(db):
    # The flight is an arrival (A): the booking has it as its return leg.
    add_flight_with_booking(db, direction="A", leg="return", scheduled_time=FLIGHT_BACK)

    assert cancel(db, direction="A", scheduled_time=FLIGHT_BACK) == "accepted"

    assert count_rows(db, "case_") == 1


def test_disruption_and_cases_are_one_unit_when_opening_cases_fails(db):
    flight_id = add_flight_with_booking(db, scheduled_time=FLIGHT_OUT)
    add_booking_on_flight(db, flight_id=flight_id)
    segments_before = segment_status(db)
    db.commit()  # the reads above opened a transaction; record_disruption needs an idle connection

    with patch("app.disruptions.open_cases", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError, match="boom"):  # only the patched failure counts
            cancel(db)

    # Neither the disruption row nor any case row is left, and the segments are not changed.
    assert count_rows(db, "disruption") == 0
    assert count_rows(db, "case_") == 0
    assert segment_status(db) == segments_before


def test_two_threads_with_the_same_webhook_open_cases_once(db, database_url, test_schema):
    flight_id = add_flight_with_booking(db, scheduled_time=FLIGHT_OUT)
    add_booking_on_flight(db, flight_id=flight_id)
    add_booking_on_flight(db, flight_id=flight_id)
    barrier = threading.Barrier(2)

    def send() -> str:
        with new_connection(database_url, test_schema) as conn:
            barrier.wait()
            return cancel(conn)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(future.result() for future in [pool.submit(send), pool.submit(send)])

    assert results == ["accepted", "duplicate"]
    assert count_rows(db, "disruption") == 1
    assert count_rows(db, "case_") == 3  # one per booking, not 2 x 3


def test_segments_of_the_flight_become_cancelled_for_active_bookings_only(db):
    flight_id = add_flight_with_booking(db, scheduled_time=FLIGHT_OUT)
    active_booking = booking_of_flight(db, flight_id)
    cancelled_booking = add_booking_on_flight(db, flight_id=flight_id, booking_status="CANCELLED")
    other_flight_id = add_flight_with_booking(db, flight_number="6H999", scheduled_time=FLIGHT_BACK)
    other_booking = booking_of_flight(db, other_flight_id)

    cancel(db)

    statuses = segment_status(db)
    assert statuses[(active_booking, flight_id)] == "cancelled"
    assert statuses[(cancelled_booking, flight_id)] == "confirmed"
    assert statuses[(other_booking, other_flight_id)] == "confirmed"


def test_re_seed_after_a_disruption_no_longer_counts_the_cancelled_segments(db):
    # RULE (step 5.4, reverses the old decision that a disruption leaves sold unchanged): sold_per_flight is
    # what the seed sends to suppliers-sim, and a cancelled segment uses no seat. So after the disruption the
    # cancelled flight has no sold passengers in the seed's numbers, and a flight with other bookings keeps them.
    # The cancelled flight's own block stays cancelled at the supplier: the PUT never touches cancelled_at
    # (suppliers-sim tests), so the lower sold number does not make the flight bookable again.
    flight_id = add_flight_with_booking(db, scheduled_time=FLIGHT_OUT)
    add_booking_on_flight(db, flight_id=flight_id)
    other_flight = add_flight_with_booking(db, flight_number="6H777", scheduled_time=FLIGHT_BACK)
    out_key = ("6H123", "D", FLIGHT_OUT)
    other_key = ("6H777", "D", FLIGHT_BACK)
    sold_before = sold_per_flight(db)
    db.commit()  # sold_per_flight only reads; end its transaction before record_disruption runs
    assert sold_before[out_key] == 4 and sold_before[other_key] == 2

    cancel(db)

    sold_after = sold_per_flight(db)
    db.commit()
    assert out_key not in sold_after  # both bookings' segments are cancelled: 0 seats
    assert sold_after[other_key] == 2  # a flight that was not disrupted is unchanged
    assert other_flight  # (the second flight exists only to show it is unchanged)


def test_second_disruption_on_the_same_booking_opens_a_contact_case(db):
    # Booking B: return on flight BACK (created with it), outbound on flight OUT.
    # Booking C: only flight OUT.
    back_flight = add_flight_with_booking(
        db, flight_number="6H999", direction="A", leg="return", scheduled_time=FLIGHT_BACK
    )
    booking_b = booking_of_flight(db, back_flight)
    out_flight = add_flight_with_booking(db, scheduled_time=FLIGHT_OUT)
    booking_c = booking_of_flight(db, out_flight)
    add_segment(db, booking_id=booking_b, flight_id=out_flight, leg="outbound")

    cancel(db)  # the outbound flight of B and the only flight of C
    assert case_statuses(db) == {("6H123", booking_b): "OPEN", ("6H123", booking_c): "OPEN"}

    assert cancel(db, flight_number="6H999", direction="A", scheduled_time=FLIGHT_BACK) == "accepted"

    # B's second disruption (its return) gets CONTACT. B's first case stays OPEN. C is unchanged.
    assert case_statuses(db) == {
        ("6H123", booking_b): "OPEN",
        ("6H123", booking_c): "OPEN",
        ("6H999", booking_b): "CONTACT",
    }
