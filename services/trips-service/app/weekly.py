"""The weekly table of flights, built from the fixture.

The fixture times are Israel local time without an offset (assumption 4 of the spec),
so the weekday is read straight from the local time, and a dated flight gets the
Israel time zone attached.
"""

import json
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

ISRAEL = ZoneInfo("Asia/Jerusalem")


@dataclass(frozen=True)
class WeeklyFlight:
    flight_number: str
    direction: str  # D = departs Ben Gurion, A = arrives
    airport_code: str
    time_of_day: time


@dataclass(frozen=True)
class DatedFlight:
    flight_number: str
    direction: str
    airport_code: str
    scheduled_time: datetime  # timezone-aware, Israel time


class WeeklyTable:
    def __init__(self, index: dict[tuple[int, str], list[WeeklyFlight]]):
        self._index = index  # (weekday, direction) -> flights, Monday is 0

    def flights_on(self, day: date, direction: str | None = None) -> list[DatedFlight]:
        """The flights that run on this date, sorted by time. No flights gives []."""
        directions = ("D", "A") if direction is None else (direction,)
        dated = []
        for d in directions:
            for flight in self._index.get((day.weekday(), d), []):
                when = datetime.combine(day, flight.time_of_day, tzinfo=ISRAEL)
                dated.append(
                    DatedFlight(flight.flight_number, flight.direction, flight.airport_code, when)
                )
        return sorted(dated, key=lambda f: (f.scheduled_time, f.flight_number))


def load_weekly_table(path: Path) -> WeeklyTable:
    rows = json.loads(Path(path).read_text())["rows"]
    unique = {}  # the same weekly flight seen in several weeks is kept once
    for row in rows:
        local = datetime.fromisoformat(row["scheduled_time"])
        key = (local.weekday(), row["direction"], row["flight_number"], local.time())
        unique[key] = WeeklyFlight(
            row["flight_number"], row["direction"], row["airport_code"], local.time()
        )

    index: dict[tuple[int, str], list[WeeklyFlight]] = {}
    for (weekday, direction, _, _), flight in unique.items():
        index.setdefault((weekday, direction), []).append(flight)
    return WeeklyTable(index)
