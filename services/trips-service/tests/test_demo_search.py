"""PR 19 design, slice B: the search field of the demo page (GET /demo?q=...).

The search filters the two flight tables on the server: by flight number, by airport code, or by a part of a
city name (English or Hebrew). The filter runs in SQL before the row limit, so no matching flight is lost.
The database is the test schema, as in the other demo tests. No network."""

from datetime import datetime, timedelta, timezone

from app.demo import MAX_ROWS, list_flights, parse_search
from tests.helpers import add_flight_with_booking

# The api fixture (the demo page's test client with the fake suppliers-sim) lives with the demo tests.
from tests.test_demo import api, suppliers  # noqa: F401

UTC = timezone.utc
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)


def outbound_flight(db, number: str, airport: str, hours: int) -> int:
    """An active outbound flight with a booking, to `airport`, `hours` after NOW + 3 days."""
    flight_id = add_flight_with_booking(
        db, flight_number=number, direction="D", scheduled_time=NOW + timedelta(days=3, hours=hours)
    )
    db.execute("UPDATE flight SET airport_code = %s WHERE id = %s", (airport, flight_id))
    db.commit()
    return flight_id


# ---------- the parser (no database) ----------


def test_a_flight_number_matches_with_or_without_the_airline_code_and_space():
    assert parse_search("6H 890") == (["890"], [])
    assert parse_search("6H890") == (["890"], [])
    assert parse_search("890") == (["890"], [])


def test_an_airport_code_matches_in_any_case():
    assert parse_search("ath") == ([], ["ATH"])
    assert parse_search("ATH")[1] == ["ATH"]


def test_a_city_part_matches_every_airport_of_that_city_in_any_case():
    _, codes = parse_search("MILAN")
    assert set(codes) == {"MXP", "BGY"}


def test_a_hebrew_city_name_matches():
    assert parse_search("אתונה") == ([], ["ATH"])


def test_a_search_that_matches_nothing_gives_nothing():
    assert parse_search("zzzz") == ([], [])


def test_a_search_longer_than_40_characters_matches_nothing():
    assert parse_search("a" * 41) == ([], [])


# ---------- the filter (database) ----------


def test_a_number_search_keeps_only_that_flight(db):
    outbound_flight(db, "7001", "TLV", 0)
    outbound_flight(db, "7002", "TLV", 1)
    numbers = [f["flight_number"] for f in list_flights(db, NOW, search=parse_search("7001"))]
    assert numbers == ["7001"]


def test_a_code_search_keeps_only_flights_to_that_airport(db):
    outbound_flight(db, "7003", "ATH", 0)
    outbound_flight(db, "7004", "MAD", 1)
    numbers = [f["flight_number"] for f in list_flights(db, NOW, search=parse_search("ath"))]
    assert numbers == ["7003"]


def test_a_city_search_keeps_every_airport_of_the_city(db):
    outbound_flight(db, "7005", "MXP", 0)
    outbound_flight(db, "7006", "BGY", 1)
    outbound_flight(db, "7007", "ATH", 2)
    numbers = [f["flight_number"] for f in list_flights(db, NOW, search=parse_search("milan"))]
    assert numbers == ["7005", "7006"]


def test_a_search_that_matches_nothing_shows_no_flight(db):
    outbound_flight(db, "7008", "ATH", 0)
    assert list_flights(db, NOW, search=parse_search("zzzz")) == []


def test_no_search_shows_every_flight(db):
    outbound_flight(db, "7009", "ATH", 0)
    outbound_flight(db, "7010", "MAD", 1)
    numbers = {f["flight_number"] for f in list_flights(db, NOW)}
    assert {"7009", "7010"} <= numbers


def test_the_filter_runs_before_the_row_limit(db):
    # MAX_ROWS flights to Tel Aviv come first in time; the one to Athens is last, and still found.
    for hour in range(MAX_ROWS):
        outbound_flight(db, str(8000 + hour), "TLV", hour)
    outbound_flight(db, "9999", "ATH", MAX_ROWS + 1)
    numbers = [f["flight_number"] for f in list_flights(db, NOW, search=parse_search("ath"))]
    assert numbers == ["9999"]


# ---------- the page (database and client) ----------


def test_the_page_shows_only_the_searched_flights_in_both_tables(api, db):
    outbound_flight(db, "7101", "ATH", 0)
    outbound_flight(db, "7102", "MAD", 1)
    body = api.get("/demo?q=ath").text
    assert "7101" in body and "7102" not in body


def test_the_page_keeps_the_language_in_the_search_form(api, db):
    outbound_flight(db, "7103", "ATH", 0)
    body = api.get("/demo?q=ath&lang=he").text
    assert 'name="lang" value="he"' in body
    assert 'lang="he"' in body


def test_the_page_has_a_show_all_link_while_searching(api, db):
    outbound_flight(db, "7104", "ATH", 0)
    body = api.get("/demo?q=ath").text
    assert "Show all flights" in body
    assert 'href="/demo"' in body


def test_the_page_says_when_nothing_matches(api, db):
    outbound_flight(db, "7105", "ATH", 0)
    body = api.get("/demo?q=zzzz").text
    assert "No flight matches this search." in body


def test_a_long_search_matches_nothing_on_the_page(api, db):
    outbound_flight(db, "7106", "ATH", 0)
    body = api.get("/demo?q=" + "a" * 41).text
    assert "7106" not in body and "No flight matches this search." in body


def test_the_search_text_is_escaped(api, db):
    body = api.get("/demo?q=%3Cscript%3Ex%3C%2Fscript%3E").text
    assert "<script>x</script>" not in body
    assert "&lt;script&gt;" in body
