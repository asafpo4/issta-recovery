"""The demo page as an operations dashboard: flights by day, summary tiles, a 4-column cases table, a route map.

No network: the database is the test schema, and suppliers-sim is the fake of the demo tests."""

import csv
import itertools
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import route_map, texts
from app.demo import group_by_day, load_summary, parse_search
from app.pages import PAGE_HEADERS
from app.route_map import AIRPORT_COORDS, CITY_NAMES
from tests.helpers import add_case, add_flight_with_booking, add_offered_case, strip_logo
from tests.test_demo import NOW, TOKEN, api, suppliers  # noqa: F401  (the page tests' fixtures)

UTC = timezone.utc
DISTANCES = Path(__file__).resolve().parents[2] / "agent-service" / "app" / "rules" / "distances.csv"
# 14 December 2026, 23:30 in Israel (UTC+2): half an hour before the Israel date changes.
LATE_EVENING = datetime(2026, 12, 14, 21, 30, tzinfo=UTC)


def flight(number: str, when: datetime, *, airport: str = "ATH", leg: str = "outbound", passengers: int = 2) -> dict:
    return {"id": int(number), "flight_number": number, "airport_code": airport, "scheduled_time": when,
            "leg": leg, "leg_label": texts.t("demo.leg." + leg), "passengers": passengers,
            "direction": "D" if leg == "outbound" else "A"}


def flight_to(db, airport: str, when: datetime, number: str = "6H123", *, leg: str = "outbound") -> int:
    direction = "D" if leg == "outbound" else "A"
    flight_id = add_flight_with_booking(db, flight_number=number, direction=direction, scheduled_time=when, leg=leg)
    db.execute("UPDATE flight SET airport_code = %s WHERE id = %s", (airport, flight_id))
    db.commit()
    return flight_id


def day_sections(html: str) -> list[str]:
    return re.findall(r"<details[^>]*>.*?</details>", html, flags=re.S)


# ---------- the days ----------


def test_the_israel_date_changes_at_midnight_in_israel_not_in_utc():
    days = group_by_day(
        [
            flight("1", datetime(2026, 12, 14, 21, 59, tzinfo=UTC)),  # 23:59 in Israel: today
            flight("2", datetime(2026, 12, 14, 22, 0, tzinfo=UTC)),  # 00:00 in Israel: tomorrow
        ],
        LATE_EVENING,
    )
    assert [(d["tag"], d["title"]) for d in days] == [
        ("TODAY", "Monday, 14 December"),
        ("TOMORROW", "Tuesday, 15 December"),
    ]
    assert [[f["time"] for f in d["flights"]] for d in days] == [["23:59"], ["00:00"]]


def test_after_israel_midnight_today_is_the_new_date_although_utc_is_still_yesterday():
    now = datetime(2026, 12, 14, 22, 30, tzinfo=UTC)  # 15 December 00:30 in Israel
    (day,) = group_by_day([flight("1", now + timedelta(hours=1))], now)
    assert (day["tag"], day["title"]) == ("TODAY", "Tuesday, 15 December")


def test_later_days_have_no_tag_and_are_closed():
    days = group_by_day([flight(str(n), LATE_EVENING + timedelta(days=n)) for n in (1, 2, 3)], LATE_EVENING)
    assert [d["tag"] for d in days] == ["TOMORROW", None, None]
    assert [d["open"] for d in days] == [True, False, False]


def test_today_and_tomorrow_are_open():
    now = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    days = group_by_day([flight(str(n), now + timedelta(days=n, hours=1)) for n in (0, 1, 2)], now)
    assert [d["open"] for d in days] == [True, True, False]


def test_while_searching_every_day_with_a_match_is_open():
    days = group_by_day([flight("1", LATE_EVENING + timedelta(days=9))], LATE_EVENING, searching=True)
    assert [d["open"] for d in days] == [True]


def test_both_directions_are_one_list_in_time_order():
    now = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    (day,) = group_by_day(
        [flight("3", now + timedelta(hours=3)), flight("1", now + timedelta(hours=1), leg="return"),
         flight("2", now + timedelta(hours=2))],
        now,
    )
    assert [f["flight_number"] for f in day["flights"]] == ["1", "2", "3"]


def test_the_day_header_counts_its_flights_in_the_singular_and_plural():
    now = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    one = group_by_day([flight("1", now + timedelta(hours=1))], now)
    two = group_by_day([flight("1", now + timedelta(hours=1)), flight("2", now + timedelta(hours=2))], now)
    assert one[0]["count_text"] == "1 flight" and two[0]["count_text"] == "2 flights"


def test_the_hebrew_days_have_hebrew_tags_and_dates():
    days = group_by_day(
        [flight("1", LATE_EVENING + timedelta(minutes=1)), flight("2", LATE_EVENING + timedelta(hours=1))],
        LATE_EVENING,
        "he",
    )
    assert [(str(d["tag"]), d["title"]) for d in days] == [
        ("היום", "יום שני, 14 בדצמבר"),
        ("מחר", "יום שלישי, 15 בדצמבר"),
    ]


@pytest.mark.parametrize("day, title", [(date(2026, 12, 19), "Saturday, 19 December"),
                                        (date(2027, 1, 3), "Sunday, 3 January")])
def test_the_date_title_in_english(day, title):
    assert texts.day_title(day, "en") == title


# ---------- the rows ----------


def test_a_row_has_time_mark_number_city_passengers_and_the_form(api, db):
    flight_id = flight_to(db, "BUS", NOW + timedelta(hours=2), "6H886", leg="return")
    (section,) = day_sections(api.get("/demo").text)
    for part in ('<span class="time">13:00</span>', "↘", '<span class="sr-only">Return flight</span>', "6H886",
                 "Batumi", "2 passengers"):
        assert part in section, part
    assert f'name="flight_id" value="{flight_id}"' in section
    assert 'action="/demo/cancel"' in section and 'formaction="/demo/delay"' in section


def test_an_outbound_row_has_the_outbound_mark(api, db):
    flight_to(db, "ATH", NOW + timedelta(hours=2))
    (section,) = day_sections(api.get("/demo").text)
    assert "↗" in section and '<span class="sr-only">Outbound flight</span>' in section
    assert "↘" not in section


def test_a_code_without_a_city_name_shows_the_code(api, db):
    flight_to(db, "XYZ", NOW + timedelta(hours=2))
    assert '<span class="city">XYZ</span>' in api.get("/demo").text


def test_the_city_is_in_hebrew_on_the_hebrew_page(api, db):
    flight_to(db, "ATH", NOW + timedelta(hours=2))
    assert '<span class="city">אתונה</span>' in api.get("/demo?lang=he").text


def test_the_page_opens_today_and_tomorrow_and_a_search_opens_the_later_day(api, db):
    flight_to(db, "ATH", NOW + timedelta(hours=2), "6H1")
    flight_to(db, "MAD", NOW + timedelta(days=5), "6H2")
    opened = ['<details class="card table-card day" open>' in s for s in day_sections(api.get("/demo").text)]
    assert opened == [True, False]
    (match,) = day_sections(api.get("/demo?q=MAD").text)
    assert match.startswith('<details class="card table-card day" open>')


def test_the_footnote_says_which_time_each_mark_means(api):
    assert texts.t("demo.times_note") in api.get("/demo").text
    assert "Flights that already left are not shown." in api.get("/demo").text


# ---------- the summary tiles ----------


def tiles(html: str) -> list[int]:
    return [int(n) for n in re.findall(r'<strong class="tile-number">(\d+)</strong>', html)]


def test_the_tiles_count_flights_by_israel_day(db):
    flight_to(db, "ATH", datetime(2026, 12, 14, 21, 45, tzinfo=UTC), "6H1")  # today, 23:45
    flight_to(db, "ATH", datetime(2026, 12, 14, 22, 0, tzinfo=UTC), "6H2")  # tomorrow, 00:00
    flight_to(db, "MAD", datetime(2026, 12, 15, 21, 59, tzinfo=UTC), "6H3", leg="return")  # tomorrow, 23:59
    flight_to(db, "ATH", datetime(2026, 12, 15, 22, 0, tzinfo=UTC), "6H4")  # the day after
    flight_to(db, "ATH", LATE_EVENING - timedelta(hours=1), "6H5")  # already left
    summary = load_summary(db, LATE_EVENING)
    assert (summary["flights_today"], summary["flights_tomorrow"]) == (1, 2)
    assert summary["today_by_airport"] == {"ATH": 1}


def test_the_case_tiles_count_all_cases_not_only_the_listed_ones(api, db, monkeypatch):
    monkeypatch.setattr("app.demo.MAX_ROWS", 2)
    for n in range(3):
        add_case(db, status="OFFERED", flight_number=f"O{n}")
    for n in range(4):
        add_case(db, status="CONTACT", flight_number=f"C{n}")
    add_case(db, status="DONE", flight_number="D0")
    html = api.get("/demo").text
    assert tiles(html)[2:] == [3, 4]
    assert len(re.findall(r'class="case-id"', html)) == 2


def test_the_tiles_are_not_changed_by_a_search(api, db):
    flight_to(db, "ATH", NOW + timedelta(hours=2), "6H1")
    flight_to(db, "MAD", NOW + timedelta(days=1), "6H2")
    assert tiles(api.get("/demo").text) == tiles(api.get("/demo?q=zzzz").text) == [1, 1, 0, 0]


# ---------- the cases ----------


@pytest.mark.parametrize(("status", "chip"), [("OFFERED", "chip chip-warn"), ("CONTACT", "chip chip-danger"),
                                             ("DONE", "chip chip-ok"), ("OPEN", "chip"), ("CHOSEN", "chip"),
                                             ("INFORMED", "chip")])
def test_the_cases_table_has_four_columns_and_a_chip_with_the_status_word(api, db, status, chip):
    case_id = add_case(db, status=status, flight_number="6H777")
    html = api.get("/demo").text
    table = re.search(r"<table class=\"cases\">.*?</table>", html, flags=re.S).group(0)
    assert re.findall(r"<th>([^<]*)</th>", table) == ["Case", "Flight", "Status", "Link"]
    cells = re.findall(r"<td[^>]*>(.*?)</td>", table, flags=re.S)
    assert cells == [str(case_id), "6H777", f'<span class="{chip}">{status}</span>', ""]


# ---------- the map ----------


def the_map(html: str) -> str:
    return re.search(r"<svg.*?</svg>", html, flags=re.S).group(0)


def test_every_city_has_coordinates():
    assert set(AIRPORT_COORDS) == set(CITY_NAMES)


def test_the_coordinates_agree_with_the_distance_table_of_the_agent():
    with DISTANCES.open(encoding="utf-8") as handle:
        table = {row["airport_code"]: float(row["distance_km"]) for row in csv.DictReader(handle)}
    for code, (latitude, longitude) in AIRPORT_COORDS.items():
        if code in table:  # OTP is not in the agent's table
            assert abs(route_map.distance_and_bearing(latitude, longitude)[0] - table[code]) < 15, code


def test_a_destination_is_in_its_real_direction_and_farther_is_farther():
    centre_x, centre_y = route_map.CENTRE
    places = {code: route_map.project(*AIRPORT_COORDS[code]) for code in ("JFK", "ZNZ", "GYD", "LCA")}
    assert places["JFK"][0] < centre_x and places["JFK"][1] < centre_y  # north-west
    assert places["ZNZ"][1] > centre_y  # south
    assert places["GYD"][0] > centre_x  # east
    length = {code: (x - centre_x) ** 2 + (y - centre_y) ** 2 for code, (x, y) in places.items()}
    assert length["LCA"] < length["GYD"] < length["ZNZ"] < length["JFK"]


def test_there_is_one_link_per_destination(api):
    links = re.findall(r'<a href="([^"]*)"', the_map(api.get("/demo").text))
    assert sorted(links) == sorted(f"/demo?q={code}" for code in CITY_NAMES)


def test_the_map_links_keep_the_language(api):
    links = re.findall(r'<a href="([^"]*)"', the_map(api.get("/demo?lang=he").text))
    assert sorted(links) == sorted(f"/demo?q={code}&amp;lang=he" for code in CITY_NAMES)


@pytest.mark.parametrize("code", sorted(CITY_NAMES))
def test_the_link_of_a_destination_searches_only_that_airport(code):
    assert parse_search(code) == ([], [code])


def test_a_destination_with_flights_today_is_green_with_its_count(api, db):
    flight_to(db, "ATH", NOW + timedelta(hours=2), "6H1")
    flight_to(db, "ATH", NOW + timedelta(hours=3), "6H2", leg="return")
    flight_to(db, "LCA", NOW + timedelta(hours=4), "6H3")
    flight_to(db, "MAD", NOW + timedelta(days=1), "6H4")  # tomorrow: grey
    svg = the_map(api.get("/demo").text)
    links = dict(re.findall(r'<a href="/demo\?q=(\w+)"(.*?)</a>', svg, flags=re.S))
    assert "ATH · 2" in links["ATH"] and 'class="dot busy"' in links["ATH"]
    assert "LCA · 1" in links["LCA"]
    assert ">MAD</text>" not in links["MAD"] and 'class="dot quiet"' in links["MAD"]  # a grey dot, no label
    assert "<title>Madrid</title>" in links["MAD"]  # the tooltip
    assert svg.count('class="route busy"') == 2 and 'class="route quiet"' not in svg  # only the two busy routes
    widths = {d["code"]: d["width"] for d in route_map.build_map({"ATH": 2, "LCA": 1})["destinations"]}
    assert widths["ATH"] > widths["LCA"] > widths["MAD"]


def test_only_the_destinations_with_flights_today_have_a_label_and_a_route(api, db):
    flight_to(db, "ATH", NOW + timedelta(hours=2), "6H1")
    flight_to(db, "LCA", NOW + timedelta(hours=4), "6H3")
    svg = the_map(api.get("/demo").text)
    assert len(re.findall(r'class="place"', svg)) == 3  # Athens, Larnaca and TLV
    assert svg.count('class="route busy"') == 2


def test_every_destination_has_a_tooltip_with_its_city_name(api):
    titles = re.findall(r"<title>([^<]*)</title>", the_map(api.get("/demo").text))
    assert len(titles) == len(CITY_NAMES) and "Madrid" in titles and "Athens" in titles


def test_the_tooltips_are_in_hebrew_on_the_hebrew_page(api):
    titles = re.findall(r"<title>([^<]*)</title>", the_map(api.get("/demo?lang=he").text))
    assert "מדריד" in titles


def test_the_map_is_self_contained(api):
    html = strip_logo(api.get("/demo").text)
    for needle in ("xmlns", "http://", "https://", "<script", "<link", "<img", "@import", "url("):
        assert needle not in html, needle


def test_the_hebrew_map_is_not_mirrored(api):
    english, hebrew = the_map(api.get("/demo").text), the_map(api.get("/demo?lang=he").text)
    assert 'direction="ltr"' in hebrew
    assert re.findall(r'c[xy]="([^"]+)"', hebrew) == re.findall(r'c[xy]="([^"]+)"', english)


def label_box(place: dict) -> tuple[float, float, float, float]:
    width = route_map.LABEL_WIDTH
    start = place["label_x"] - width if place["anchor"] == "end" else place["label_x"]
    return start, place["label_y"] - 13, start + width, place["label_y"] + 4


def test_a_quiet_destination_has_no_text_and_no_leader():
    places = {d["code"]: d for d in route_map.build_map({"ATH": 2})["destinations"]}
    assert places["MAD"]["text"] is None and places["MAD"]["leader"] is None
    assert places["ATH"]["text"] == "ATH · 2"
    assert sorted(code for code, d in places.items() if d["text"]) == ["ATH"]


def test_no_two_labels_overlap_and_no_label_covers_a_dot():
    # Every destination shown with a two-digit count: the widest labels. Any smaller set of shown labels is a subset
    # of these pairs, so it cannot overlap either.
    places = route_map.build_map({code: 99 for code in CITY_NAMES})["destinations"]
    boxes = {place["code"]: label_box(place) for place in places}
    for (first, a), (second, b) in itertools.combinations(boxes.items(), 2):
        assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1], f"{first} overlaps {second}"
    for code, box in boxes.items():
        for place in places:
            x, y = place["x"], place["y"]
            assert not (box[0] - 5 < x < box[2] + 5 and box[1] - 5 < y < box[3] + 5), f"{code} covers {place['code']}"


def test_every_label_and_dot_is_inside_the_picture():
    built = route_map.build_map({code: 99 for code in CITY_NAMES})
    left, top, width, height = built["view_box"]
    for place in built["destinations"]:
        box = label_box(place)
        assert left <= box[0] and box[2] <= left + width and top <= box[1] and box[3] <= top + height, place["code"]


# ---------- the page stays safe ----------


def test_the_security_header_did_not_change(api):
    assert api.get("/demo").headers["content-security-policy"] == PAGE_HEADERS["Content-Security-Policy"]


def test_the_page_does_not_ask_suppliers_sim_anything(api, db, suppliers):
    add_offered_case(db, token=TOKEN, refund=("3060.00", "0.00"))
    assert api.get("/demo").status_code == 200
    assert suppliers.requests == []
