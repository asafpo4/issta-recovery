import json
from datetime import datetime
from pathlib import Path

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "flights.json"
FIELDS = {
    "flight_number", "direction", "airport_code", "country", "scheduled_time", "updated_time", "status",
}


def load_rows():
    return json.loads(FIXTURE.read_text())["rows"]


def test_fixture_loads_and_is_not_empty():
    assert load_rows()


def test_every_row_has_all_fields():
    for row in load_rows():
        assert set(row) == FIELDS


def test_no_domestic_rows():
    assert all(row["country"] != "ISRAEL" for row in load_rows())


def test_direction_is_d_or_a():
    assert {row["direction"] for row in load_rows()} <= {"D", "A"}


def test_scheduled_time_parses():
    for row in load_rows():
        datetime.fromisoformat(row["scheduled_time"])


def test_no_two_rows_share_the_same_key():
    keys = []
    for row in load_rows():
        t = datetime.fromisoformat(row["scheduled_time"])
        keys.append((row["flight_number"], row["direction"], t.weekday(), t.time().isoformat()))
    assert len(keys) == len(set(keys))
