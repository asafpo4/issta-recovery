"""Task 3b-2: the repair gives the verified email to old bookings, so every future flight is covered.

Fake travelers only. The address in these tests is fake."""

import logging
from datetime import timedelta

import pytest

from app.seed import SeedParams, SupplierError, read_state, repair_verified_coverage
from tests.test_seed import NOW, FakeSuppliers, make_table, seed, weekly_rows

MINE = "verified@example.org"

# Query A of runbook block 28, with the time as a parameter: future flights, not disrupted, with an active booking
# on a segment that is not cancelled, and no booking with the verified address. Expected: no rows.
QUERY_A = """
    SELECT f.flight_number, f.direction, f.scheduled_time
    FROM flight f
    JOIN segment s ON s.flight_id = f.id AND s.status <> 'cancelled'
    JOIN booking b ON b.id = s.booking_id AND b.status = 'ACTIVE'
    WHERE f.scheduled_time > %s
      AND NOT EXISTS (SELECT 1 FROM disruption d WHERE d.flight_id = f.id)
    GROUP BY f.id
    HAVING bool_or(lower(trim(b.traveler_email)) = lower(trim(%s))) IS NOT TRUE
"""


@pytest.fixture
def table(tmp_path):
    return make_table(tmp_path, weekly_rows())


def flight(db, number, hours, direction="D"):
    return db.execute(
        "INSERT INTO flight (flight_number, direction, airport_code, scheduled_time) VALUES (%s, %s, 'ATH', %s) "
        "RETURNING id",
        (number, direction, NOW + timedelta(hours=hours)),
    ).fetchone()[0]


def booking(db, out_id, ret_id=None, email="fake@example.com", status="ACTIVE"):
    booking_id = db.execute(
        "INSERT INTO booking (traveler_name, traveler_email, passenger_count, package_price, status) "
        "VALUES ('Test Traveler', %s, 2, 500, %s) RETURNING id",
        (email, status),
    ).fetchone()[0]
    for leg, flight_id in (("outbound", out_id), ("return", ret_id)):
        if flight_id is not None:
            db.execute("INSERT INTO segment (booking_id, flight_id, leg) VALUES (%s, %s, %s)", (booking_id, flight_id, leg))
    db.commit()
    return booking_id


def disrupt(db, flight_id, booking_id=None):
    """A disruption on a flight, and a case for the booking when one is given."""
    disruption_id = db.execute(
        "INSERT INTO disruption (flight_id, type, source, notice_at) VALUES (%s, 'CANCELLED', 'AIRLINE_WEBHOOK', %s) "
        "RETURNING id",
        (flight_id, NOW),
    ).fetchone()[0]
    if booking_id:
        db.execute("INSERT INTO case_ (booking_id, disruption_id) VALUES (%s, %s)", (booking_id, disruption_id))
    db.commit()


def case_for(db, booking_id, flight_id):
    """A case on a booking, as if another flight of it was disrupted. The flight itself stays undisrupted."""
    other = flight(db, "OTHER" + str(booking_id), 500)
    disrupt(db, other, booking_id)


def email_of(db, booking_id):
    return db.execute("SELECT traveler_email FROM booking WHERE id = %s", (booking_id,)).fetchone()[0]


def verified_count(db):
    return db.execute("SELECT count(*) FROM booking WHERE traveler_email = %s", (MINE,)).fetchone()[0]


# ---- read_state: the covered set ----


def test_read_state_covered_has_the_future_flights_with_a_verified_booking(db):
    a, b = flight(db, "A", 10), flight(db, "B", 30, "A")
    booking(db, a, b, email=MINE)
    _, _, _, covered = read_state(db, NOW, MINE)
    assert {k[0] for k in covered} == {"A", "B"}


def test_read_state_covered_matches_the_address_without_case_or_spaces(db):
    a = flight(db, "A", 10)
    booking(db, a, email="  Verified@Example.ORG ")
    assert {k[0] for k in read_state(db, NOW, MINE)[3]} == {"A"}


def test_read_state_covered_ignores_past_disrupted_cancelled_and_other_bookings(db):
    past, disrupted, cancelled, other = flight(db, "P", -5), flight(db, "D", 10), flight(db, "C", 11), flight(db, "O", 12)
    booking(db, past, email=MINE)
    booking(db, disrupted, email=MINE)
    disrupt(db, disrupted)
    cancelled_booking = booking(db, cancelled, email=MINE)
    db.execute("UPDATE segment SET status = 'cancelled' WHERE booking_id = %s", (cancelled_booking,))
    booking(db, other, email="fake@example.com")
    booking(db, flight(db, "X", 13), email=MINE, status="CANCELLED")
    db.commit()
    assert read_state(db, NOW, MINE)[3] == set()


def test_read_state_covered_is_empty_without_a_verified_address(db):
    booking(db, flight(db, "A", 10), email=MINE)
    assert read_state(db, NOW)[3] == set()
    assert read_state(db, NOW, "")[3] == set()


# ---- the repair ----


def test_the_repair_covers_old_data(db, table):
    seed(db, table, NOW, SeedParams())  # no verified address: all fake
    assert db.execute(QUERY_A, (NOW, MINE)).fetchall()  # the problem exists
    changed, skipped = repair_verified_coverage(db, NOW, MINE)
    assert changed > 0 and skipped == 0
    assert db.execute(QUERY_A, (NOW, MINE)).fetchall() == []
    assert verified_count(db) == changed


def test_a_second_repair_changes_nothing(db, table):
    seed(db, table, NOW, SeedParams())
    repair_verified_coverage(db, NOW, MINE)
    before = db.execute("SELECT id, traveler_email FROM booking ORDER BY id").fetchall()
    assert repair_verified_coverage(db, NOW, MINE) == (0, 0)
    assert db.execute("SELECT id, traveler_email FROM booking ORDER BY id").fetchall() == before


def test_the_repair_gives_few_bookings_the_address(db, table):
    seed(db, table, NOW, SeedParams())
    changed, _ = repair_verified_coverage(db, NOW, MINE)
    flights = db.execute(
        "SELECT count(DISTINCT s.flight_id) FROM segment s JOIN flight f ON f.id = s.flight_id WHERE f.scheduled_time > %s",
        (NOW,),
    ).fetchone()[0]
    assert (flights + 1) // 2 <= changed <= flights


def test_one_booking_covers_both_legs(db):
    out, ret = flight(db, "A", 10), flight(db, "B", 30, "A")
    first = booking(db, out, ret)
    booking(db, out)  # a booking on the outbound only
    booking(db, ret, None)  # and one on the return flight only
    assert repair_verified_coverage(db, NOW, MINE) == (1, 0)
    assert email_of(db, first) == MINE


def test_a_booking_with_a_case_is_never_changed_and_its_flight_is_uncovered(db):
    a = flight(db, "A", 10)
    only = booking(db, a)
    case_for(db, only, a)
    assert repair_verified_coverage(db, NOW, MINE) == (0, 1)
    assert email_of(db, only) == "fake@example.com"


def test_a_booking_with_a_case_is_skipped_for_one_without(db):
    a = flight(db, "A", 10)
    with_case = booking(db, a)
    case_for(db, with_case, a)
    free = booking(db, a)
    assert repair_verified_coverage(db, NOW, MINE) == (1, 0)
    assert email_of(db, with_case) == "fake@example.com"
    assert email_of(db, free) == MINE


def test_a_cancelled_segment_needs_no_cover(db):
    a = flight(db, "A", 10)
    booking_id = booking(db, a)
    db.execute("UPDATE segment SET status = 'cancelled' WHERE booking_id = %s", (booking_id,))
    db.commit()
    assert repair_verified_coverage(db, NOW, MINE) == (0, 0)
    assert email_of(db, booking_id) == "fake@example.com"


def test_a_disrupted_flight_needs_no_cover(db):
    a = flight(db, "A", 10)
    booking_id = booking(db, a)
    disrupt(db, a)  # a disruption with no case for the booking
    assert repair_verified_coverage(db, NOW, MINE) == (0, 0)
    assert email_of(db, booking_id) == "fake@example.com"


def test_a_past_flight_needs_no_cover_but_the_future_return_does(db):
    past, ret = flight(db, "P", -24), flight(db, "R", 30, "A")
    abroad = booking(db, past, ret)
    assert repair_verified_coverage(db, NOW, MINE) == (1, 0)
    assert email_of(db, abroad) == MINE


def test_a_past_only_booking_is_left_alone(db):
    past = flight(db, "P", -24)
    booking_id = booking(db, past)
    assert repair_verified_coverage(db, NOW, MINE) == (0, 0)
    assert email_of(db, booking_id) == "fake@example.com"


def test_a_cancelled_booking_is_left_alone(db):
    a = flight(db, "A", 10)
    booking_id = booking(db, a, status="CANCELLED")
    assert repair_verified_coverage(db, NOW, MINE) == (0, 0)
    assert email_of(db, booking_id) == "fake@example.com"


def test_the_repair_never_shrinks_the_set(db):
    a = flight(db, "A", 10)
    first = booking(db, a, email=MINE)
    second = booking(db, a)
    third = booking(db, flight(db, "B", 11), email=MINE)  # more than needed: stays
    assert repair_verified_coverage(db, NOW, MINE) == (0, 0)
    assert [email_of(db, x) for x in (first, second, third)] == [MINE, "fake@example.com", MINE]


def test_an_already_covered_flight_is_not_given_a_second_booking(db):
    a = flight(db, "A", 10)
    booking(db, a, email=MINE)
    booking(db, a)
    assert repair_verified_coverage(db, NOW, MINE) == (0, 0)


def test_the_repair_does_not_touch_other_fields(db):
    a = flight(db, "A", 10)
    booking_id = booking(db, a)
    repair_verified_coverage(db, NOW, MINE)
    row = db.execute(
        "SELECT traveler_name, passenger_count, package_price, status FROM booking WHERE id = %s", (booking_id,)
    ).fetchone()
    assert row == ("Test Traveler", 2, 500, "ACTIVE")


# ---- no verified address, and the log ----


@pytest.mark.parametrize("address", [None, ""])
def test_the_repair_is_skipped_without_a_verified_address(db, caplog, address):
    a = flight(db, "A", 10)
    booking_id = booking(db, a)
    with caplog.at_level(logging.INFO, logger="app.seed"):
        assert repair_verified_coverage(db, NOW, address) == (0, 0)
    assert email_of(db, booking_id) == "fake@example.com"
    assert [r.getMessage() for r in caplog.records] == ["repair: skipped, no verified address is set"]


def test_the_log_has_counts_only(db, caplog):
    a = flight(db, "A", 10)
    booking(db, a)
    blocked = booking(db, flight(db, "B", 11))
    case_for(db, blocked, None)
    with caplog.at_level(logging.INFO, logger="app.seed"):
        repair_verified_coverage(db, NOW, MINE)
    messages = [r.getMessage() for r in caplog.records]
    assert messages == ["repair: 1 bookings got the verified address, 1 flights left uncovered (all their bookings have cases)"]
    assert "verified@" not in " ".join(messages) and "example.org" not in " ".join(messages)


# ---- seed() runs the repair ----


def test_seed_with_a_verified_address_leaves_no_future_flight_uncovered(db, table):
    seed(db, table, NOW, SeedParams())  # old data, fake only
    result = seed(db, table, NOW, SeedParams(verified_email=MINE))
    assert result.repaired > 0 and result.uncovered == 0
    assert db.execute(QUERY_A, (NOW, MINE)).fetchall() == []


def test_seed_twice_with_a_verified_address_changes_nothing_the_second_time(db, table):
    seed(db, table, NOW, SeedParams(verified_email=MINE))
    before = db.execute("SELECT id, traveler_email FROM booking ORDER BY id").fetchall()
    second = seed(db, table, NOW, SeedParams(verified_email=MINE))
    assert second.repaired == 0 and second.bookings == 0
    assert db.execute("SELECT id, traveler_email FROM booking ORDER BY id").fetchall() == before


def test_new_data_with_a_verified_address_needs_no_repair(db, table):
    result = seed(db, table, NOW, SeedParams(verified_email=MINE))
    assert result.bookings > 0 and result.repaired == 0
    assert db.execute(QUERY_A, (NOW, MINE)).fetchall() == []


def test_a_supplier_failure_does_not_stop_the_repair(db, table):
    seed(db, table, NOW, SeedParams())
    with pytest.raises(SupplierError):
        seed(db, table, NOW, SeedParams(verified_email=MINE), FakeSuppliers(status=500))
    assert db.execute(QUERY_A, (NOW, MINE)).fetchall() == []
