"""Cases are opened in booking order, so a lower booking number always has the lower case number."""

from datetime import datetime, timezone

from app.disruptions import record_disruption
from tests.helpers import add_booking_on_flight, add_flight_with_booking, add_segment

WHEN = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)


def test_case_numbers_follow_booking_numbers(db):
    flight_id = add_flight_with_booking(db, scheduled_time=WHEN)
    ids = [
        db.execute(
            "INSERT INTO booking (traveler_name, traveler_email, passenger_count, package_price) "
            "VALUES ('T', 't@example.com', 1, 500) RETURNING id"
        ).fetchone()[0]
        for _ in range(40)
    ]
    for booking_id in reversed(ids):  # the segments are stored in the opposite order
        add_segment(db, booking_id=booking_id, flight_id=flight_id, leg="outbound")

    db.commit()
    record_disruption(db, flight_number="6H123", direction="D", scheduled_time=WHEN,
                      notice_at=datetime(2026, 12, 5, tzinfo=timezone.utc))

    bookings = [row[0] for row in db.execute("SELECT booking_id FROM case_ ORDER BY id").fetchall()]
    db.rollback()
    assert bookings == sorted(bookings) and len(bookings) == 41
