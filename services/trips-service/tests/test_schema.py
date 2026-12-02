import psycopg
import pytest

from app.db import init_schema


def add_flight(db, number="6H123", direction="D", when="2026-12-10 10:00+00"):
    return db.execute(
        "INSERT INTO flight (flight_number, direction, airport_code, scheduled_time) "
        "VALUES (%s, %s, 'ATH', %s) RETURNING id",
        (number, direction, when),
    ).fetchone()[0]


def add_booking(db):
    return db.execute(
        "INSERT INTO booking (traveler_name, traveler_email, passenger_count, package_price) "
        "VALUES ('A', 'a@example.com', 2, 1000) RETURNING id"
    ).fetchone()[0]


def add_segment(db, booking_id, flight_id, leg):
    db.execute(
        "INSERT INTO segment (booking_id, flight_id, leg) VALUES (%s, %s, %s)",
        (booking_id, flight_id, leg),
    )


def add_disruption(db, flight_id, type_="CNL"):
    return db.execute(
        "INSERT INTO disruption (flight_id, type, source, notice_at) "
        "VALUES (%s, %s, 'airline', now()) RETURNING id",
        (flight_id, type_),
    ).fetchone()[0]


def test_init_schema_twice_changes_nothing(db, test_schema):
    add_flight(db)
    db.commit()

    init_schema(db, test_schema)

    assert db.execute("SELECT count(*) FROM flight").fetchone()[0] == 1


def test_duplicate_flight_rejected(db):
    add_flight(db)

    with pytest.raises(psycopg.errors.UniqueViolation):
        add_flight(db)


def test_same_number_other_time_is_another_flight(db):
    add_flight(db, when="2026-12-10 10:00+00")

    add_flight(db, when="2026-12-17 10:00+00")


def test_flight_direction_must_be_d_or_a(db):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_flight(db, direction="X")


def test_seeded_at_is_null_by_default(db):
    flight_id = add_flight(db)

    row = db.execute("SELECT seeded_at FROM flight WHERE id = %s", (flight_id,)).fetchone()

    assert row[0] is None


def test_two_segments_allowed(db):
    booking = add_booking(db)
    out, back = add_flight(db), add_flight(db, "6H124", "A")

    add_segment(db, booking, out, "outbound")
    add_segment(db, booking, back, "return")

    assert db.execute("SELECT count(*) FROM segment").fetchone()[0] == 2


def test_duplicate_leg_rejected(db):
    booking = add_booking(db)
    out, back = add_flight(db), add_flight(db, "6H124", "A")
    add_segment(db, booking, out, "outbound")

    with pytest.raises(psycopg.errors.UniqueViolation):
        add_segment(db, booking, back, "outbound")


def test_third_segment_rejected(db):
    booking = add_booking(db)
    out, back = add_flight(db), add_flight(db, "6H124", "A")
    add_segment(db, booking, out, "outbound")
    add_segment(db, booking, back, "return")

    with pytest.raises(psycopg.errors.DatabaseError):
        add_segment(db, booking, out, "stopover")


def test_second_case_for_same_booking_and_disruption_rejected(db):
    booking = add_booking(db)
    disruption = add_disruption(db, add_flight(db))
    sql_text = "INSERT INTO case_ (booking_id, disruption_id) VALUES (%s, %s)"
    db.execute(sql_text, (booking, disruption))

    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute(sql_text, (booking, disruption))


def test_second_disruption_for_same_flight_rejected(db):
    flight = add_flight(db)
    add_disruption(db, flight, "CNL")

    with pytest.raises(psycopg.errors.UniqueViolation):
        add_disruption(db, flight, "DELAY")


def test_disruption_on_another_flight_accepted_whatever_the_type(db):
    add_disruption(db, add_flight(db, "6H123"), "CNL")

    add_disruption(db, add_flight(db, "6H124", "A"), "DELAY")


def test_disruption_type_is_not_checked_by_the_database(db):
    add_disruption(db, add_flight(db), "DELAY")


def test_case_token_must_be_unique(db):
    disruption = add_disruption(db, add_flight(db))
    first, second = add_booking(db), add_booking(db)
    insert = "INSERT INTO case_ (booking_id, disruption_id, token) VALUES (%s, %s, 'abc')"
    db.execute(insert, (first, disruption))

    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute(insert, (second, disruption))
