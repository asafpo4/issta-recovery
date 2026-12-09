import dataclasses
import json
from datetime import date, datetime, timedelta

import httpx2
import psycopg
import pytest

from app.seed import (
    BLOCK_SIZE,
    MAX_BOOKED_PER_FLIGHT,
    SeedParams,
    SupplierError,
    all_flights_in_horizon,
    main,
    plan_bookings,
    read_state,
    seed as run_seed,
    send_blocks,
    sold_per_flight,
    write_bookings,
)
from app.config import get_settings
from app.weekly import ISRAEL, load_weekly_table
from tests.helpers import add_booking_on_flight, add_flight_with_booking

# 2026-12-08 is a Tuesday.
NOW = datetime(2026, 12, 8, 8, 0, tzinfo=ISRAEL)


def row(number, direction, code, local_time):
    return {"flight_number": number, "direction": direction, "airport_code": code, "scheduled_time": local_time}


def weekly_rows(skip_days=(6,)):
    """Two destinations, one outbound and one return a day. Day k=0 is Tuesday 2026-12-01.
    By default k=6 (Monday) has no flights."""
    rows = []
    for k in range(7):
        if k in skip_days:
            continue
        day = f"2026-12-{1 + k:02d}"
        for n, code in ((1, "ATH"), (2, "LCA")):
            rows.append(row(f"6H{n}{k}0", "D", code, f"{day}T10:00:00"))
            rows.append(row(f"6H{n}{k}1", "A", code, f"{day}T20:00:00"))
    return rows


def make_table(tmp_path, rows):
    path = tmp_path / "flights.json"
    path.write_text(json.dumps({"rows": rows}))
    return load_weekly_table(path)


@pytest.fixture
def table(tmp_path):
    return make_table(tmp_path, weekly_rows())


def plan(table, **changes):
    params = SeedParams(**changes)
    return plan_bookings(table, NOW, params, set(), params.cap, {})


URL = "http://127.0.0.1:8001"


class FakeSuppliers:
    """A fake suppliers-sim: remembers every request body, answers 200 with the count."""

    def __init__(self, status=200):
        self.status = status
        self.bodies = []

    def __call__(self, request):
        body = json.loads(request.content)
        self.bodies.append(body)
        if self.status != 200:
            return httpx2.Response(self.status, json={"error": "boom"})
        return httpx2.Response(200, json={"received": len(body["blocks"])})

    def client(self):
        return httpx2.Client(transport=httpx2.MockTransport(self))


@pytest.fixture
def suppliers():
    return FakeSuppliers()


def seed(db, table, now, params, suppliers=None):
    """The seed with a fake suppliers-sim, so the tests of the bookings stay offline."""
    fake = suppliers or FakeSuppliers()
    return run_seed(db, table, now, params, URL, fake.client())


def count(db, name):
    return db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]


def local_date(value):
    return value.astimezone(ISRAEL).date()


# ---- pure plan ----


def test_block_keeps_half_free():
    assert MAX_BOOKED_PER_FLIGHT * 2 <= BLOCK_SIZE


def test_same_seed_same_plan_other_seed_other_plan(table):
    assert plan(table) == plan(table)
    assert plan(table) != plan(table, random_seed=7)


def test_cap_is_respected(table):
    bookings = plan(table, cap=20)
    assert 0 < sum(b.passenger_count for b in bookings) <= 20


def test_no_passengers_left_gives_no_bookings(table):
    assert plan_bookings(table, NOW, SeedParams(), set(), 0, {}) == []


def test_return_is_same_destination_4_to_11_nights_later(table):
    bookings = plan(table)
    assert bookings
    for b in bookings:
        nights = (b.return_flight.scheduled_time.date() - b.outbound.scheduled_time.date()).days
        assert b.outbound.airport_code == b.return_flight.airport_code
        assert 4 <= nights <= 11
        assert b.return_flight.scheduled_time > b.outbound.scheduled_time


def test_first_flight_must_depart_more_than_6_hours_from_now(tmp_path):
    rows = weekly_rows() + [
        row("6H900", "D", "ATH", "2026-12-01T13:00:00"),  # 5h ahead
        row("6H901", "D", "ATH", "2026-12-01T14:00:00"),  # exactly 6h ahead: not "more than"
        row("6H902", "D", "ATH", "2026-12-01T15:00:00"),  # 7h ahead
    ]
    bookings = plan(make_table(tmp_path, rows), horizon_days=1)
    today = {b.outbound.flight_number for b in bookings if b.outbound.scheduled_time.date() == NOW.date()}
    assert "6H902" in today
    assert not {"6H900", "6H901"} & today


def test_some_travelers_are_already_abroad_with_a_future_return(table):
    bookings = plan(table)
    abroad = [b for b in bookings if b.outbound.scheduled_time < NOW]
    assert abroad
    for b in abroad:
        assert b.outbound.scheduled_time >= NOW - timedelta(days=3)
        assert b.return_flight.scheduled_time > NOW
    assert sum(b.passenger_count for b in abroad) <= 0.10 * 1000


def test_weekday_with_no_flights_gives_no_bookings(table, tmp_path):
    assert all(b.outbound.scheduled_time.weekday() != 0 for b in plan(table, horizon_days=16))  # no Monday
    only_tuesday = make_table(tmp_path, [r for r in weekly_rows() if r["scheduled_time"].startswith("2026-12-01")])
    monday = datetime(2026, 12, 7, 9, 0, tzinfo=ISRAEL)  # Fri, Sat, Sun before it have no flights
    assert plan_bookings(only_tuesday, monday, SeedParams(horizon_days=1), set(), 1000, {}) == []


def test_verified_email_covers_every_future_flight_with_few_bookings(table):
    # Task 3b-1: was "one booking per outbound flight". Now every future flight, D or A, has one, and a booking
    # can cover two of them, so there are never more verified bookings than flights.
    mine = "verified@example.org"
    with_email = plan(table, verified_email=mine)
    flights = {
        (x.flight_number, x.direction, x.scheduled_time)
        for b in with_email
        for x in (b.outbound, b.return_flight)
        if x.scheduled_time > NOW
    }
    covered = {
        (x.flight_number, x.direction, x.scheduled_time)
        for b in with_email
        if b.traveler_email == mine
        for x in (b.outbound, b.return_flight)
    }
    assert flights <= covered
    assert sum(b.traveler_email == mine for b in with_email) <= len(flights)
    assert all(b.traveler_email.endswith("@example.com") for b in plan(table))


# ---- with the database ----


def test_seed_twice_adds_nothing(db, table):
    first = seed(db, table, NOW, SeedParams())
    assert first.bookings > 0
    before = [count(db, t) for t in ("flight", "booking", "segment")]
    second = seed(db, table, NOW, SeedParams())
    assert second == dataclasses.replace(second, flights=0, bookings=0, passengers=0)
    assert [count(db, t) for t in ("flight", "booking", "segment")] == before


def test_a_later_run_adds_only_the_new_date(db, table):
    seed(db, table, NOW, SeedParams(horizon_days=5))  # 2026-12-08 to 2026-12-12
    old_ids = {r[0] for r in db.execute("SELECT id FROM booking")}
    old_dates = {local_date(r[0]) for r in db.execute("SELECT scheduled_time FROM flight WHERE seeded_at IS NOT NULL")}

    seed(db, table, NOW, SeedParams(horizon_days=6))  # adds 2026-12-13
    new_ids = {r[0] for r in db.execute("SELECT id FROM booking")} - old_ids
    assert new_ids
    added = {
        local_date(r[0])
        for r in db.execute(
            "SELECT f.scheduled_time FROM segment s JOIN flight f ON f.id = s.flight_id "
            "WHERE s.leg = 'outbound' AND s.booking_id = ANY(%s)",
            (list(new_ids),),
        )
    }
    assert added == {date(2026, 12, 13)}
    assert old_dates  # something was seeded the first time


def test_return_flights_are_never_marked_seeded(db, table):
    seed(db, table, NOW, SeedParams())
    assert count(db, "flight") > 0
    assert db.execute("SELECT count(*) FROM flight WHERE direction = 'A' AND seeded_at IS NOT NULL").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM flight WHERE direction = 'D' AND seeded_at IS NULL").fetchone()[0] == 0


def test_every_booking_has_two_segments_and_the_cap_holds(db, table):
    seed(db, table, NOW, SeedParams(cap=60))
    assert count(db, "segment") == 2 * count(db, "booking")
    assert 0 < db.execute("SELECT sum(passenger_count) FROM booking").fetchone()[0] <= 60
    _, active, _, _ = read_state(db, NOW)
    assert active == db.execute("SELECT sum(passenger_count) FROM booking").fetchone()[0]


def test_no_flight_has_more_than_10_booked_passengers(db, table):
    seed(db, table, NOW, SeedParams(horizon_days=16, cap=1000))
    rows = db.execute(
        "SELECT s.flight_id, sum(b.passenger_count) FROM segment s JOIN booking b ON b.id = s.booking_id "
        "GROUP BY s.flight_id"
    ).fetchall()
    assert rows
    assert max(total for _, total in rows) <= MAX_BOOKED_PER_FLIGHT


def test_database_return_matches_the_rule(db, table):
    seed(db, table, NOW, SeedParams())
    rows = db.execute(
        """
        SELECT o.airport_code, r.airport_code, o.scheduled_time, r.scheduled_time
        FROM booking b
        JOIN segment so ON so.booking_id = b.id AND so.leg = 'outbound'
        JOIN segment sr ON sr.booking_id = b.id AND sr.leg = 'return'
        JOIN flight o ON o.id = so.flight_id
        JOIN flight r ON r.id = sr.flight_id
        """
    ).fetchall()
    assert rows
    for out_code, ret_code, out_time, ret_time in rows:
        assert out_code == ret_code
        assert 4 <= (local_date(ret_time) - local_date(out_time)).days <= 11


def test_a_flight_is_never_seeded_without_its_bookings(db, table):
    bookings = plan(table)
    last = bookings[-1]
    last_group = [b for b in bookings if b.outbound == last.outbound]
    assert bookings[0].outbound != last.outbound
    bookings[-1] = dataclasses.replace(last, passenger_count=0)  # breaks the CHECK, after its siblings

    with pytest.raises(psycopg.errors.CheckViolation):
        write_bookings(db, bookings, NOW)

    # the earlier flights are complete; the failed flight left nothing, not even seeded_at
    assert count(db, "booking") == len(bookings) - len(last_group)
    failed = db.execute(
        "SELECT count(*) FROM flight WHERE flight_number = %s AND scheduled_time = %s",
        (last.outbound.flight_number, last.outbound.scheduled_time),
    ).fetchone()[0]
    assert failed == 0
    assert db.execute("SELECT count(*) FROM flight WHERE seeded_at IS NOT NULL").fetchone()[0] > 0


def test_weekday_with_no_flights_adds_nothing_to_the_database(db, tmp_path):
    only_tuesday = make_table(tmp_path, [r for r in weekly_rows() if r["scheduled_time"].startswith("2026-12-01")])
    monday = datetime(2026, 12, 7, 9, 0, tzinfo=ISRAEL)
    result = seed(db, only_tuesday, monday, SeedParams(horizon_days=1))
    assert result.bookings == 0
    assert count(db, "flight") == 0


# ---- seat blocks ----


def test_all_flights_in_horizon_has_d_and_a_flights_with_no_bookings(table):
    flights = all_flights_in_horizon(table, NOW, horizon_days=2)  # no bookings exist at all
    assert {"D", "A"} <= {f.direction for f in flights}
    days = {f.scheduled_time.date() for f in flights}
    assert date(2026, 12, 5) in days  # NOW minus 3 days (ABROAD_DAYS)
    assert date(2026, 12, 20) in days  # the last day is horizon (2) + 11 - 1 = 12 days after NOW
    assert date(2026, 12, 6) in days  # a Sunday is a weekday of the table


def test_all_flights_in_horizon_covers_the_return_of_the_last_day(table):
    flights = all_flights_in_horizon(table, NOW, horizon_days=16)
    last_outbound_day = NOW.date() + timedelta(days=15)
    assert max(f.scheduled_time.date() for f in flights) >= last_outbound_day + timedelta(days=11)


def test_every_flight_with_bookings_keeps_enough_seats(db, table, suppliers):
    seed(db, table, NOW, SeedParams(), suppliers)
    blocks = {(b["flight_number"], b["direction"], b["scheduled_time"]): b for b in suppliers.bodies[-1]["blocks"]}
    assert blocks
    sold = sold_per_flight(db)
    assert sold
    for (number, direction, when), booked in sold.items():
        block = blocks[(number, direction, when.astimezone(ISRAEL).isoformat())]
        assert block["sold"] == booked <= MAX_BOOKED_PER_FLIGHT
        assert block["total"] - block["sold"] >= 10


def test_sold_per_flight_matches_the_booked_passengers(db, table):
    seed(db, table, NOW, SeedParams())
    sold = sold_per_flight(db)
    # each booking has an outbound and a return segment, so every passenger is counted twice
    assert sum(sold.values()) == 2 * db.execute("SELECT sum(passenger_count) FROM booking").fetchone()[0]
    outbound = db.execute(
        "SELECT f.flight_number, f.direction, f.scheduled_time, sum(b.passenger_count) FROM segment s "
        "JOIN booking b ON b.id = s.booking_id JOIN flight f ON f.id = s.flight_id "
        "WHERE s.leg = 'outbound' GROUP BY f.id"
    ).fetchall()
    for number, direction, when, total in outbound:
        assert sold[(number, direction, when)] == total


def test_send_blocks_sends_the_right_json(table, suppliers):
    flights = all_flights_in_horizon(table, NOW, 1)
    first = flights[0]
    key = (first.flight_number, first.direction, first.scheduled_time)
    with suppliers.client() as client:
        assert send_blocks(flights, {key: 7}, URL + "/", client) == len(flights)
    (body,) = suppliers.bodies
    assert len(body["blocks"]) == len(flights)
    assert body["blocks"][0] == {
        "flight_number": first.flight_number,
        "direction": first.direction,
        "airport_code": first.airport_code,
        "scheduled_time": first.scheduled_time.isoformat(),
        "total": BLOCK_SIZE,
        "sold": 7,
    }
    assert all(b["total"] == BLOCK_SIZE for b in body["blocks"])
    assert all(b["sold"] == 0 for b in body["blocks"][1:])  # no booking, nothing sold
    assert all(datetime.fromisoformat(b["scheduled_time"]).tzinfo for b in body["blocks"])


def test_a_rerun_sends_the_same_json_and_still_sends(db, table, suppliers):
    seed(db, table, NOW, SeedParams(), suppliers)
    second = seed(db, table, NOW, SeedParams(), suppliers)
    assert second.bookings == 0  # nothing new was written
    assert len(suppliers.bodies) == 2  # but the blocks were sent again
    assert suppliers.bodies[0] == suppliers.bodies[1]
    assert second.blocks_sent == len(suppliers.bodies[1]["blocks"])


def test_an_error_answer_raises_and_keeps_the_bookings(db, table):
    with pytest.raises(SupplierError, match="500"):
        seed(db, table, NOW, SeedParams(), FakeSuppliers(status=500))
    assert count(db, "booking") > 0
    assert seed(db, table, NOW, SeedParams()).bookings == 0  # a rerun adds nothing but sends the blocks


def test_an_unreachable_server_raises(table):
    def down(request):
        raise httpx2.ConnectError("refused", request=request)

    client = httpx2.Client(transport=httpx2.MockTransport(down))
    with pytest.raises(SupplierError, match="unreachable"):
        send_blocks(all_flights_in_horizon(table, NOW, 1), {}, URL, client)


@pytest.mark.parametrize("status", [None, 500])
def test_main_exits_non_zero_with_a_clear_message(db, table, monkeypatch, tmp_path, capsys, status):
    path = tmp_path / "flights.json"
    path.write_text(json.dumps({"rows": weekly_rows()}))
    monkeypatch.setattr("sys.argv", ["seed", "--fixture", str(path)])
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("SUPPLIERS_URL", URL)
    monkeypatch.setattr("app.seed.connect", lambda: db)
    monkeypatch.setattr("app.seed.init_schema", lambda conn: None)

    def answer(request):
        if status is None:
            raise httpx2.ConnectError("refused", request=request)
        return httpx2.Response(status, text="boom")

    real_client = httpx2.Client
    monkeypatch.setattr("app.seed.httpx2.Client", lambda **kw: real_client(transport=httpx2.MockTransport(answer)))
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code not in (0, None)
    assert "Seed stopped" in str(exc.value.code)
    assert "bookings are saved" in str(exc.value.code)


def test_sold_per_flight_ignores_cancelled_segments(db):
    # A cancelled segment uses no seat (step 5.4): refunded and re-booked travelers do not count on the old flight.
    flight_id = add_flight_with_booking(db, scheduled_time=datetime(2026, 12, 8, 13, 30, tzinfo=ISRAEL))
    other_booking = add_booking_on_flight(db, flight_id=flight_id)
    key = ("6H123", "D", datetime(2026, 12, 8, 13, 30, tzinfo=ISRAEL))
    assert sold_per_flight(db)[key] == 4  # two bookings, 2 passengers each
    db.rollback()

    db.execute("UPDATE segment SET status = 'cancelled' WHERE booking_id = %s", (other_booking,))
    db.commit()

    assert sold_per_flight(db)[key] == 2
    db.rollback()
    db.execute("UPDATE segment SET status = 'cancelled'")
    db.commit()
    assert key not in sold_per_flight(db)
    db.rollback()


def test_segments_that_changed_or_are_confirmed_still_count(db):
    flight_id = add_flight_with_booking(db, scheduled_time=datetime(2026, 12, 8, 13, 30, tzinfo=ISRAEL))
    db.execute("UPDATE segment SET status = 'time_changed'")
    db.commit()

    assert sold_per_flight(db)[("6H123", "D", datetime(2026, 12, 8, 13, 30, tzinfo=ISRAEL))] == 2
    db.rollback()
    assert flight_id
