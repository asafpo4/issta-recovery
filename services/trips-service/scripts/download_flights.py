"""Download Israir international flights from data.gov.il and MERGE them into the fixture.

Read-only on the web. The feed covers about 4 days, so one run covers 4 weekdays.
Run it again on another day to add the missing weekdays.
Key of a flight: (flight number, direction, weekday, time of day). Same key: the newest row wins.
"""
import json
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

RESOURCE_ID = "e83f763b-b7d7-479e-b172-ae981ddc6de5"
URL = "https://data.gov.il/api/3/action/datastore_search"
FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "flights.json"

# feed field -> our field
FIELDS = {
    "CHFLTN": "flight_number",
    "CHAORD": "direction",  # D = departure, A = arrival
    "CHLOC1": "airport_code",
    "CHLOCCT": "country",
    "CHSTOL": "scheduled_time",
    "CHPTOL": "updated_time",
    "CHRMINE": "status",
}


def key(row):
    t = datetime.fromisoformat(row["scheduled_time"])
    return (row["flight_number"], row["direction"], t.weekday(), t.time().isoformat())


def download():
    query = urllib.parse.urlencode(
        {"resource_id": RESOURCE_ID, "filters": json.dumps({"CHOPER": "6H"}), "limit": 1000}
    )
    with urllib.request.urlopen(f"{URL}?{query}", timeout=30) as response:
        records = json.load(response)["result"]["records"]
    rows = [{new: r[old] for old, new in FIELDS.items()} for r in records]
    return [r for r in rows if r["country"] != "ISRAEL"]  # drop domestic flights


def main():
    flights = {}
    if FIXTURE.exists():
        for row in json.loads(FIXTURE.read_text())["rows"]:
            flights[key(row)] = row
    new_rows = download()
    for row in new_rows:
        flights[key(row)] = row  # the newest version wins
    rows = sorted(flights.values(), key=lambda r: (r["scheduled_time"], r["flight_number"]))
    FIXTURE.parent.mkdir(exist_ok=True)
    data = {
        "source": f"data.gov.il resource {RESOURCE_ID}, CHOPER=6H, international only",
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rows": rows,
    }
    FIXTURE.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    print(f"downloaded {len(new_rows)} rows, fixture now has {len(rows)}")


if __name__ == "__main__":
    main()
