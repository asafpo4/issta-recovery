"""app/smoke.py (step 18.6): the data of the deploy smoke test, on the temporary test database."""

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import smoke
from app.smoke import SMOKE_EMAIL, SMOKE_FLIGHT_NUMBER, SmokeError

NOW = datetime(2026, 12, 9, 10, 30, tzinfo=timezone.utc)
AGENT_HANDLER = Path(__file__).resolve().parents[2] / "agent-service" / "app" / "handler.py"
# Every table of the schema. The "other tables" tests compare all of them.
ALL_TABLES = [
    "flight", "booking", "segment", "disruption", "case_", "offer", "notification", "email_delivery", "hotel_stay",
]


def counts(db) -> dict[str, int]:
    return {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ALL_TABLES}


def dump(db) -> dict[str, list]:
    return {t: db.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in ALL_TABLES}


def add_chain(db, flight_number: str, email: str, *, status: str = "OFFERED", delivery: str = "SKIPPED") -> dict:
    """A flight, booking, segment, disruption, case, two offers (one chosen), notification, email_delivery and
    hotel_stay: every kind of row that can hang on a flight."""
    when = NOW + timedelta(days=40)
    flight = db.execute(
        "INSERT INTO flight (flight_number, direction, airport_code, scheduled_time) VALUES (%s, 'D', 'ATH', %s) RETURNING id",
        (flight_number, when),
    ).fetchone()[0]
    booking = db.execute(
        "INSERT INTO booking (traveler_name, traveler_email, passenger_count, package_price) "
        "VALUES ('Some Traveler', %s, 2, 500) RETURNING id",
        (email,),
    ).fetchone()[0]
    db.execute("INSERT INTO segment (booking_id, flight_id, leg) VALUES (%s, %s, 'outbound')", (booking, flight))
    disruption = db.execute(
        "INSERT INTO disruption (flight_id, type, source, notice_at) VALUES (%s, 'CANCELLED', 'airline', %s) RETURNING id",
        (flight, NOW),
    ).fetchone()[0]
    case = db.execute(
        "INSERT INTO case_ (booking_id, disruption_id, status) VALUES (%s, %s, %s) RETURNING id",
        (booking, disruption, status),
    ).fetchone()[0]
    offer = db.execute(
        "INSERT INTO offer (case_id, kind, refund_amount) VALUES (%s, 'REFUND', 100) RETURNING id", (case,)
    ).fetchone()[0]
    db.execute("INSERT INTO offer (case_id, kind, refund_amount) VALUES (%s, 'REFUND', 50)", (case,))
    db.execute("UPDATE case_ SET chosen_offer_id = %s WHERE id = %s", (offer, case))
    notification = db.execute(
        "INSERT INTO notification (case_id, channel, body) VALUES (%s, 'email', 'text') RETURNING id", (case,)
    ).fetchone()[0]
    db.execute("INSERT INTO email_delivery (notification_id, status) VALUES (%s, %s)", (notification, delivery))
    db.execute(
        "INSERT INTO hotel_stay (booking_id, check_in, check_out, nightly_price, price_paid, free_cancel_until) "
        "VALUES (%s, '2027-01-10', '2027-01-12', 100, 200, '2027-01-01')",
        (booking,),
    )
    db.commit()
    return {"flight": flight, "booking": booking, "case": case}


def test_the_prefix_is_the_one_of_the_agent_handler():
    # Two services cannot import each other: the same text is checked in the source of the other one.
    found = re.search(r'^SMOKE_PREFIX = "([^"]+)"', AGENT_HANDLER.read_text(), re.MULTILINE)
    assert found is not None
    assert smoke.SMOKE_PREFIX == found.group(1)
    assert SMOKE_FLIGHT_NUMBER.startswith(smoke.SMOKE_PREFIX)


# ---- create ----


def test_create_makes_exactly_one_flight_booking_and_segment(db):
    smoke.create(db, NOW)
    assert counts(db) == {t: 0 for t in ALL_TABLES} | {"flight": 1, "booking": 1, "segment": 1}


def test_create_flight_is_far_ahead_outbound_and_a_smoke_number(db):
    made = smoke.create(db, NOW)
    number, direction, when = db.execute("SELECT flight_number, direction, scheduled_time FROM flight").fetchone()
    assert (number, direction) == (SMOKE_FLIGHT_NUMBER, "D")
    assert number.startswith(smoke.SMOKE_PREFIX)
    assert abs((when - (NOW + timedelta(days=300))).total_seconds()) <= 24 * 3600
    assert when.utcoffset() == timedelta(0)
    assert (made.flight_number, made.direction, made.scheduled_time) == (number, direction, when)


def test_create_traveler_has_the_address_that_is_never_emailed(db):
    smoke.create(db, NOW)
    email, status, passengers = db.execute("SELECT traveler_email, status, passenger_count FROM booking").fetchone()
    assert (email, status) == (SMOKE_EMAIL, "ACTIVE")
    assert email.endswith(".invalid")  # the reserved test name: no real mailbox can have it
    assert passengers >= 1
    assert db.execute("SELECT leg, status FROM segment").fetchone() == ("outbound", "confirmed")


def test_create_twice_refuses_and_changes_nothing(db):
    smoke.create(db, NOW)
    before = dump(db)
    with pytest.raises(SmokeError, match="cleanup"):
        smoke.create(db, NOW)
    assert dump(db) == before


def test_create_leaves_the_other_tables_alone(db):
    add_chain(db, "6H777", "someone@example.com")
    before = dump(db)
    smoke.create(db, NOW)
    after = dump(db)
    assert after["flight"][:1] == before["flight"]  # the old row is untouched
    for table in ("disruption", "case_", "offer", "notification", "email_delivery", "hotel_stay"):
        assert after[table] == before[table]


def test_run_create_prints_the_flight_and_nothing_personal(db):
    out = smoke.run("create", db, NOW)
    number, direction, when = out.split()
    assert (number, direction) == (SMOKE_FLIGHT_NUMBER, "D")
    assert when.endswith("Z") and datetime.fromisoformat(when.replace("Z", "+00:00")).utcoffset() == timedelta(0)
    assert "@" not in out and "Smoke" not in out


# ---- cleanup ----


def test_cleanup_removes_the_smoke_data_and_every_row_made_from_it(db):
    add_chain(db, SMOKE_FLIGHT_NUMBER, SMOKE_EMAIL)
    assert all(n == 1 for t, n in counts(db).items() if t != "offer") and counts(db)["offer"] == 2
    assert smoke.cleanup(db) == 1
    assert counts(db) == {t: 0 for t in ALL_TABLES}


def test_cleanup_removes_what_create_made(db):
    smoke.create(db, NOW)
    assert smoke.cleanup(db) == 1
    assert counts(db) == {t: 0 for t in ALL_TABLES}


def test_cleanup_twice_is_safe(db):
    add_chain(db, SMOKE_FLIGHT_NUMBER, SMOKE_EMAIL)
    assert smoke.cleanup(db) == 1
    assert smoke.cleanup(db) == 0
    assert counts(db) == {t: 0 for t in ALL_TABLES}


def test_cleanup_on_an_empty_database_removes_nothing(db):
    assert smoke.cleanup(db) == 0


def test_cleanup_refuses_a_flight_that_is_not_a_smoke_flight(db):
    add_chain(db, "6H123", "someone@example.com")
    before = dump(db)
    for bad in ("6H123", "6HSMK1", "smk001", ""):  # SMK in the middle, other capitals, empty
        with pytest.raises(SmokeError, match="not a smoke flight"):
            smoke.cleanup(db, bad)
    assert dump(db) == before


def test_cleanup_touches_nothing_else(db):
    other = add_chain(db, "6H123", "someone@example.com")
    add_chain(db, SMOKE_FLIGHT_NUMBER, SMOKE_EMAIL)
    others_before = {
        "flight": db.execute("SELECT * FROM flight WHERE flight_number = '6H123'").fetchall(),
        "booking": db.execute("SELECT * FROM booking WHERE id = %s", (other["booking"],)).fetchall(),
        "case_": db.execute("SELECT * FROM case_ WHERE id = %s", (other["case"],)).fetchall(),
        "offer": db.execute("SELECT * FROM offer WHERE case_id = %s ORDER BY id", (other["case"],)).fetchall(),
    }
    smoke.cleanup(db)
    assert counts(db) == {t: 0 for t in ALL_TABLES} | {
        "flight": 1, "booking": 1, "segment": 1, "disruption": 1, "case_": 1, "offer": 2,
        "notification": 1, "email_delivery": 1, "hotel_stay": 1,
    }
    assert others_before["flight"] == db.execute("SELECT * FROM flight").fetchall()
    assert others_before["booking"] == db.execute("SELECT * FROM booking").fetchall()
    assert others_before["case_"] == db.execute("SELECT * FROM case_").fetchall()
    assert others_before["offer"] == db.execute("SELECT * FROM offer ORDER BY id").fetchall()


def test_cleanup_does_not_delete_a_booking_that_also_flies_on_a_real_flight(db):
    # A smoke booking never has a second flight. A booking that has one is real data: it is kept, and because the
    # smoke flight is still used by it, the whole cleanup stops.
    chain = add_chain(db, SMOKE_FLIGHT_NUMBER, SMOKE_EMAIL)
    real = db.execute(
        "INSERT INTO flight (flight_number, direction, airport_code, scheduled_time) "
        "VALUES ('6H123', 'A', 'ATH', %s) RETURNING id",
        (NOW + timedelta(days=50),),
    ).fetchone()[0]
    db.execute("INSERT INTO segment (booking_id, flight_id, leg) VALUES (%s, %s, 'return')", (chain["booking"], real))
    db.commit()
    before = dump(db)
    with pytest.raises(SmokeError, match="still used"):
        smoke.cleanup(db)
    assert dump(db) == before


def test_cleanup_stops_and_deletes_nothing_when_a_real_offer_points_at_the_smoke_flight(db):
    chain = add_chain(db, SMOKE_FLIGHT_NUMBER, SMOKE_EMAIL)
    real = add_chain(db, "6H123", "someone@example.com")
    db.execute("UPDATE offer SET kind = 'ALTERNATIVE', flight_id = %s WHERE case_id = %s", (chain["flight"], real["case"]))
    db.commit()
    before = dump(db)
    with pytest.raises(SmokeError, match="still used"):
        smoke.cleanup(db)
    assert dump(db) == before  # the transaction was rolled back: no half cleanup


def test_cleanup_connection_is_usable_after_a_refusal(db):
    add_chain(db, "6H123", "someone@example.com")
    with pytest.raises(SmokeError):
        smoke.cleanup(db, "6H123")
    assert db.execute("SELECT 1").fetchone() == (1,)


# ---- status ----


def test_status_without_data_says_none(db):
    assert smoke.status(db) == "case=none email=none"


def test_status_after_create_has_no_case_yet(db):
    smoke.create(db, NOW)
    assert smoke.status(db) == "case=none email=none"


@pytest.mark.parametrize("case_status, delivery", [("OFFERED", "SKIPPED"), ("CONTACT", "SENT"), ("OPEN", "RETRY")])
def test_status_shows_the_case_and_the_email(db, case_status, delivery):
    add_chain(db, SMOKE_FLIGHT_NUMBER, SMOKE_EMAIL, status=case_status, delivery=delivery)
    assert smoke.status(db) == f"case={case_status} email={delivery}"


def test_status_email_is_none_before_the_email_worker_ran(db):
    chain = add_chain(db, SMOKE_FLIGHT_NUMBER, SMOKE_EMAIL)
    db.execute("DELETE FROM email_delivery")
    db.commit()
    assert smoke.status(db) == "case=OFFERED email=none"
    assert chain["case"]


def test_status_ignores_the_cases_of_other_flights(db):
    add_chain(db, "6H123", "someone@example.com", status="DONE")
    assert smoke.status(db) == "case=none email=none"


# ---- run ----


def test_run_cleanup_says_how_many_flights_it_removed(db):
    smoke.create(db, NOW)
    assert smoke.run("cleanup", db, NOW) == "removed 1"
    assert smoke.run("cleanup", db, NOW) == "removed 0"


def test_run_status(db):
    assert smoke.run("status", db, NOW) == "case=none email=none"


def test_run_unknown_command_is_refused(db):
    with pytest.raises(SmokeError, match="usage"):
        smoke.run("drop", db, NOW)


def test_the_module_has_no_way_to_empty_a_table():
    # Deleting is only done by row, inside cleanup, which checks the prefix first.
    source = Path(smoke.__file__).read_text().upper()
    assert "TRUNCATE" not in source
    assert "DROP " not in source
