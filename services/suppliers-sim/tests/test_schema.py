import psycopg
import pytest

from app.db import init_schema


def add_block(db, number="6H123", direction="D", when="2026-12-10 10:00+00", total=20, sold=0, held=0):
    return db.execute(
        "INSERT INTO seat_block (flight_number, direction, airport_code, scheduled_time, total, sold, held) "
        "VALUES (%s, %s, 'ATH', %s, %s, %s, %s) RETURNING id",
        (number, direction, when, total, sold, held),
    ).fetchone()[0]


def add_hold(db, block_id, case_id="case-1", passengers=2, status="HELD"):
    return db.execute(
        "INSERT INTO seat_hold (seat_block_id, case_id, passengers, status, expires_at) "
        "VALUES (%s, %s, %s, %s, '2026-12-11 10:00+00') RETURNING id",
        (block_id, case_id, passengers, status),
    ).fetchone()[0]


def test_init_schema_twice_changes_nothing(db, test_schema):
    add_block(db)
    db.commit()

    init_schema(db, test_schema)

    assert db.execute("SELECT count(*) FROM seat_block").fetchone()[0] == 1


def test_duplicate_flight_rejected(db):
    add_block(db)

    with pytest.raises(psycopg.errors.UniqueViolation):
        add_block(db)


def test_same_number_other_time_is_another_flight(db):
    add_block(db, when="2026-12-10 10:00+00")

    add_block(db, when="2026-12-17 10:00+00")


def test_direction_must_be_d_or_a(db):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_block(db, direction="X")


def test_sold_above_total_rejected(db):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_block(db, total=20, sold=21)


def test_negative_sold_rejected(db):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_block(db, sold=-1)


def test_total_must_be_positive(db):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_block(db, total=0, sold=0)


def test_held_starts_at_zero(db):
    block_id = add_block(db)

    assert db.execute("SELECT held FROM seat_block WHERE id = %s", (block_id,)).fetchone()[0] == 0


def test_sold_plus_held_above_total_rejected_on_insert(db):
    with pytest.raises(psycopg.errors.CheckViolation, match="seat_block_seats_ck"):
        add_block(db, total=20, sold=10, held=11)


def test_sold_plus_held_exactly_total_is_allowed(db):
    add_block(db, total=20, sold=10, held=10)


def test_update_that_holds_one_seat_too_many_is_rejected(db):
    block_id = add_block(db, total=20, sold=10, held=9)

    with pytest.raises(psycopg.errors.CheckViolation, match="seat_block_seats_ck"):
        db.execute("UPDATE seat_block SET held = held + 2 WHERE id = %s", (block_id,))


def test_negative_held_rejected(db):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_block(db, held=-1)


def test_same_case_and_flight_cannot_have_two_holds(db):
    block_id = add_block(db)
    add_hold(db, block_id)

    with pytest.raises(psycopg.errors.UniqueViolation):
        add_hold(db, block_id)


def test_same_case_on_another_flight_is_another_hold(db):
    add_hold(db, add_block(db, number="6H123"))

    add_hold(db, add_block(db, number="6H200"))


def test_hold_passengers_must_be_positive(db):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_hold(db, add_block(db), passengers=0)


def test_hold_status_must_be_known(db):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_hold(db, add_block(db), status="LOST")


def test_hold_needs_an_existing_block(db):
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        add_hold(db, block_id=999999)
