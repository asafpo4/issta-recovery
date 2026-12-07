"""The job carries the hotel stay of a case, only when the booking has one."""

from datetime import datetime, timezone

from app.jobs import build_job
from tests.helpers import add_case


def disruption_of(db, case_id):
    row = db.execute("SELECT disruption_id, booking_id FROM case_ WHERE id = %s", (case_id,)).fetchone()
    db.rollback()
    return row


def test_a_stay_is_sent_with_its_case(db):
    case_id = add_case(db)
    disruption_id, booking_id = disruption_of(db, case_id)
    db.execute("INSERT INTO segment (booking_id, flight_id, leg) SELECT %s, flight_id, 'outbound' FROM disruption "
               "WHERE id = %s ON CONFLICT DO NOTHING", (booking_id, disruption_id))
    db.execute(
        "INSERT INTO hotel_stay (booking_id, check_in, check_out, nightly_price, price_paid, free_cancel_until) "
        "VALUES (%s, '2026-12-20', '2026-12-25', 600, 3000, '2025-12-20')",
        (booking_id,),
    )
    db.commit()

    (case,) = build_job(db, disruption_id)["cases"]

    assert case["hotel"] == {"check_in": "2026-12-20", "check_out": "2026-12-25",
                             "nightly_price": "600.00", "free_cancel_until": "2025-12-20"}


def test_a_flight_only_booking_has_no_hotel_key(db):
    case_id = add_case(db)
    disruption_id, booking_id = disruption_of(db, case_id)
    db.execute("INSERT INTO segment (booking_id, flight_id, leg) SELECT %s, flight_id, 'outbound' FROM disruption "
               "WHERE id = %s ON CONFLICT DO NOTHING", (booking_id, disruption_id))
    db.commit()

    (case,) = build_job(db, disruption_id)["cases"]

    assert "hotel" not in case
