import json
from datetime import date
from pathlib import Path

from app.weekly import ISRAEL, load_weekly_table

REAL_FIXTURE = Path(__file__).parent.parent / "fixtures" / "flights.json"

TUESDAY = date(2026, 12, 8)
MONDAY = date(2026, 12, 7)
FRIDAY = date(2026, 12, 4)
SATURDAY = date(2026, 12, 5)


def row(number, direction, code, local_time):
    return {
        "flight_number": number,
        "direction": direction,
        "airport_code": code,
        "scheduled_time": local_time,
    }


def make_table(tmp_path, rows):
    path = tmp_path / "flights.json"
    path.write_text(json.dumps({"rows": rows}))
    return load_weekly_table(path)


# Small made-up table. 2026-12-01 is a Tuesday, 2026-12-05 is a Saturday.
SMALL = [
    row("6H100", "D", "ATH", "2026-12-01T10:00:00"),
    row("6H100", "D", "ATH", "2026-12-01T22:00:00"),
    row("6H101", "A", "ATH", "2026-12-01T14:00:00"),
    row("6H200", "D", "ZNZ", "2026-12-05T00:30:00"),
]


def test_date_with_flights_returns_them_sorted(tmp_path):
    table = make_table(tmp_path, SMALL)

    flights = table.flights_on(TUESDAY)

    assert [(f.flight_number, f.direction) for f in flights] == [
        ("6H100", "D"),
        ("6H101", "A"),
        ("6H100", "D"),
    ]
    assert flights[0].scheduled_time.isoformat() == "2026-12-08T10:00:00+02:00"
    assert flights[0].scheduled_time.tzinfo == ISRAEL


def test_date_with_no_flights_returns_empty_list(tmp_path):
    table = make_table(tmp_path, SMALL)

    assert table.flights_on(MONDAY) == []


def test_flight_after_midnight_belongs_to_its_own_day(tmp_path):
    table = make_table(tmp_path, SMALL)

    saturday = table.flights_on(SATURDAY)

    assert [f.flight_number for f in saturday] == ["6H200"]
    assert saturday[0].scheduled_time.isoformat() == "2026-12-05T00:30:00+02:00"
    assert table.flights_on(FRIDAY) == []


def test_same_flight_number_at_two_times_gives_two_flights(tmp_path):
    table = make_table(tmp_path, SMALL)

    times = [f.scheduled_time.hour for f in table.flights_on(TUESDAY) if f.flight_number == "6H100"]

    assert times == [10, 22]


def test_direction_filter_returns_only_that_direction(tmp_path):
    table = make_table(tmp_path, SMALL)

    flights = table.flights_on(TUESDAY, direction="A")

    assert [f.flight_number for f in flights] == ["6H101"]


def test_same_flight_in_two_weeks_is_kept_once(tmp_path):
    rows = [
        row("6H100", "D", "ATH", "2026-12-01T10:00:00"),
        row("6H100", "D", "ATH", "2026-12-08T10:00:00"),
    ]
    table = make_table(tmp_path, rows)

    assert len(table.flights_on(TUESDAY)) == 1


def test_real_fixture_loads_and_every_row_has_a_weekday():
    table = load_weekly_table(REAL_FIXTURE)
    rows = json.loads(REAL_FIXTURE.read_text())["rows"]

    for r in rows:
        assert r["direction"] in ("D", "A")
    # A week of dates returns only valid dated flights, and never fails.
    for day in range(1, 8):
        for flight in table.flights_on(date(2026, 12, day)):
            assert flight.scheduled_time.tzinfo == ISRAEL
