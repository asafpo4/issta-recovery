"""Tests for the demo page (step 5.5): GET /demo and POST /demo/cancel.

The page exists only under APP_ENV=local. The suppliers-sim client is always a fake on a MockTransport,
so no test reaches a real service. The aws tests only set environment variables: no network, no AWS.
"""

import json
import logging
import re
from datetime import datetime, timedelta, timezone

import httpx2
import psycopg
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.demo import get_demo_client, load_demo
from app.internal import get_now
from app.main import app
from app.webhooks import get_db
from tests.helpers import (
    add_booking_on_flight,
    add_case,
    add_flight_with_booking,
    add_flight_without_booking,
    add_offered_case,
    count_rows,
    new_connection,
)

UTC = timezone.utc
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
TOKEN = "T" * 43  # a string of the right shape
HEADERS = {
    "cache-control": "no-store",
    "referrer-policy": "no-referrer",
    "x-content-type-options": "nosniff",
    "x-robots-tag": "noindex",
}
FORM = {"content-type": "application/x-www-form-urlencoded"}
TABLES = ["flight", "booking", "segment", "disruption", "case_", "offer", "notification"]


class FakeSuppliers:
    """A fake suppliers-sim. It records every request and answers with `respond` (default: 200, trips said accepted)."""

    def __init__(self, respond=None):
        self.requests: list[httpx2.Request] = []
        self.respond = respond or self.accepted
        self.client = httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(self.handle))

    @staticmethod
    def accepted(request):
        body = json.loads(request.content)
        return httpx2.Response(200, json={**body, "notice_at": "2026-12-05T09:00:00Z", "trips_answer": "accepted"})

    def handle(self, request):
        self.requests.append(request)
        return self.respond(request)

    def body(self, index: int = 0) -> dict:
        return json.loads(self.requests[index].content)


@pytest.fixture
def suppliers():
    return FakeSuppliers()


@pytest.fixture
def api(db, database_url, test_schema, suppliers):
    # Every request gets its own connection on the test schema. The clock is fixed at NOW.
    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_now] = lambda: NOW
    app.dependency_overrides[get_demo_client] = lambda: suppliers.client
    yield TestClient(app)
    app.dependency_overrides.clear()


def check_page_headers(response):
    assert response.headers["content-type"].startswith("text/html")
    for name, value in HEADERS.items():
        assert response.headers[name] == value
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


def cancel(api, flight_id, *, body=None, **headers):
    content = body if body is not None else f"flight_id={flight_id}".encode()
    return api.post("/demo/cancel", content=content, headers={**FORM, **headers}, follow_redirects=False)


def set_aws(monkeypatch):
    # Under aws the queue endpoint must be empty. Only environment variables change: no network is used.
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")
    get_settings.cache_clear()


def days_cells(html: str) -> list[str]:
    return re.findall(r'class="days">([^<]*)<', html)


def flight_ids(html: str) -> list[int]:
    return [int(v) for v in re.findall(r'name="flight_id" value="(\d+)"', html)]


def in_days(days: float, **more) -> dict:
    return {"scheduled_time": NOW + timedelta(days=days), **more}


# ---------- only under APP_ENV=local ----------


def test_the_page_under_local_is_200_with_all_headers(api):
    response = api.get("/demo")
    assert response.status_code == 200
    check_page_headers(response)


def test_the_page_under_aws_is_404_and_shows_nothing(api, db, monkeypatch):
    add_offered_case(db, token=TOKEN, refund=("3060.00", "1530.00"))
    set_aws(monkeypatch)
    response = api.get("/demo")
    assert response.status_code == 404
    check_page_headers(response)
    assert TOKEN not in response.text
    for text in ("6H123", "REFUND", "Cases", "Flights with active bookings"):
        assert text not in response.text


def test_the_cancel_under_aws_is_404_and_calls_nobody(api, db, suppliers, monkeypatch):
    flight_id = add_flight_with_booking(db, **in_days(10))
    set_aws(monkeypatch)
    response = cancel(api, flight_id)
    assert response.status_code == 404
    check_page_headers(response)
    assert suppliers.requests == []


def test_a_get_on_the_cancel_path_is_405(api):
    assert api.get("/demo/cancel").status_code == 405


# ---------- the flights table ----------


def test_the_table_shows_the_flight_with_its_days_and_passengers(api, db):
    flight_id = add_flight_with_booking(db, flight_number="6H123", **in_days(10))
    add_booking_on_flight(db, flight_id=flight_id)  # a second booking of 2 passengers: 4 in all
    html = api.get("/demo").text
    assert "6H123" in html
    assert "Ben Gurion to TLV" in html
    assert "2026-12-15 11:00" in html  # 09:00 UTC is 11:00 in Israel (UTC+2 in December)
    assert days_cells(html) == ["10.0"]
    assert re.search(r'class="passengers">4<', html)
    assert flight_ids(html) == [flight_id]
    assert 'action="/demo/cancel"' in html and "Cancel" in html


@pytest.mark.parametrize(
    ("delta", "shown"),
    [
        (timedelta(days=14), "14.0"),
        (timedelta(days=14) - timedelta(minutes=1), "13.9"),  # rounded down: never 14.0 before 14 days
        (timedelta(days=7), "7.0"),
        (timedelta(days=7) - timedelta(seconds=1), "6.9"),
        (timedelta(days=3, hours=5), "3.2"),
        (timedelta(hours=1), "0.0"),
        (timedelta(seconds=1), "0.0"),
    ],
)
def test_days_are_rounded_down_to_one_decimal(api, db, delta, shown):
    add_flight_with_booking(db, scheduled_time=NOW + delta)
    assert days_cells(api.get("/demo").text) == [shown]


def test_only_active_confirmed_outbound_flights_are_listed(api, db):
    when = in_days(5)
    add_flight_with_booking(db, flight_number="6HOK1", **when)
    add_flight_with_booking(db, flight_number="6HREF", booking_status="REFUNDED", **when)
    add_flight_without_booking(db, flight_number="6HNOB", **when)
    add_flight_with_booking(db, flight_number="6HRET", leg="return", **when)
    cancelled = add_flight_with_booking(db, flight_number="6HCAN", **when)
    db.execute("UPDATE segment SET status = 'cancelled' WHERE flight_id = %s", (cancelled,))
    db.commit()
    html = api.get("/demo").text
    assert "6HOK1" in html
    for hidden in ("6HREF", "6HNOB", "6HRET", "6HCAN"):
        assert hidden not in html


def test_the_flights_are_in_time_order(api, db):
    add_flight_with_booking(db, flight_number="6HLATE", **in_days(9))
    add_flight_with_booking(db, flight_number="6HSOON", **in_days(2))
    add_flight_with_booking(db, flight_number="6HMID", **in_days(5))
    html = api.get("/demo").text
    assert html.index("6HSOON") < html.index("6HMID") < html.index("6HLATE")


def test_a_flight_that_already_left_is_not_listed(api, db):
    add_flight_with_booking(db, flight_number="6HPAST", scheduled_time=NOW - timedelta(days=2))
    add_flight_with_booking(db, flight_number="6HJUST", scheduled_time=NOW - timedelta(seconds=1))
    add_flight_with_booking(db, flight_number="6HNOW", scheduled_time=NOW)  # departing right now: not future
    add_flight_with_booking(db, flight_number="6HNEXT", scheduled_time=NOW + timedelta(seconds=1))
    html = api.get("/demo").text
    assert "6HNEXT" in html
    for hidden in ("6HPAST", "6HJUST", "6HNOW"):
        assert hidden not in html


def test_the_days_are_never_negative(api, db):
    for hours in (-50, -1, 0, 1, 30, 400):
        add_flight_with_booking(db, flight_number=f"6H{hours + 100}", scheduled_time=NOW + timedelta(hours=hours))
    cells = days_cells(api.get("/demo").text)
    assert cells and all(not cell.startswith("-") and float(cell) >= 0 for cell in cells)


def test_the_page_says_that_flights_that_left_are_not_shown(api):
    html = api.get("/demo").text
    assert "Flights that already left are not shown: a traveler abroad is handled in M2." in html


def test_the_page_has_the_notice_legend(api):
    html = api.get("/demo").text
    assert "14.0 or more" in html and "7.0 to under 14.0" in html and "under 7.0" in html


def test_201_flights_show_the_200_nearest(api, db):
    for i in range(1, 202):
        add_flight_with_booking(db, flight_number=f"N{i:03d}", scheduled_time=NOW + timedelta(hours=i))
    html = api.get("/demo").text
    assert len(flight_ids(html)) == 200
    assert "N001" in html and "N200" in html and "N201" not in html


# ---------- the cancel button ----------


def test_the_cancel_sends_the_flight_like_the_airline_and_redirects(api, db, suppliers):
    flight_id = add_flight_with_booking(db, flight_number="6H123", **in_days(10))
    response = cancel(api, flight_id)
    assert response.status_code == 303
    assert response.headers["location"] == "/demo"
    check_page_headers_303(response)
    assert len(suppliers.requests) == 1
    request = suppliers.requests[0]
    assert request.method == "POST" and request.url.path == "/airline/cancellations"
    assert suppliers.body() == {
        "flight_number": "6H123",
        "direction": "D",
        "scheduled_time": "2026-12-15T09:00:00Z",
    }
    assert request.headers["x-request-id"]
    # The airline simulator needs no key to be told to cancel: no key of ours is sent.
    assert not [name for name in request.headers if "key" in name.lower() or name.lower() == "authorization"]


def check_page_headers_303(response):
    for name, value in HEADERS.items():
        assert response.headers[name] == value


@pytest.mark.parametrize("answer", ["accepted", "duplicate", "ignored"])
def test_every_answer_of_the_airline_ends_in_a_redirect(api, db, suppliers, answer):
    suppliers.respond = lambda request: httpx2.Response(200, json={"trips_answer": answer})
    flight_id = add_flight_with_booking(db, **in_days(10))
    assert cancel(api, flight_id).status_code == 303


@pytest.mark.parametrize(
    "body",
    [b"", b"flight_id=abc", b"flight_id=0", b"flight_id=-1", b"flight_id=1&flight_id=2", b"other=1", b"flight_id=999999"],
)
def test_a_bad_or_unknown_flight_id_is_404_and_calls_nobody(api, db, suppliers, body):
    add_flight_with_booking(db, **in_days(10))
    response = cancel(api, 0, body=body)
    assert response.status_code == 404
    check_page_headers(response)
    assert suppliers.requests == []


def test_a_body_that_is_too_big_is_404_and_calls_nobody(api, db, suppliers):
    flight_id = add_flight_with_booking(db, **in_days(10))
    response = cancel(api, flight_id, body=b"flight_id=" + str(flight_id).encode() + b"&x=" + b"a" * 2000)
    assert response.status_code == 404
    assert suppliers.requests == []


def test_a_flight_that_is_not_in_the_table_cannot_be_cancelled(api, db, suppliers):
    when = in_days(5)
    refunded = add_flight_with_booking(db, flight_number="6HREF", booking_status="REFUNDED", **when)
    returning = add_flight_with_booking(db, flight_number="6HRET", leg="return", **when)
    unbooked = add_flight_with_booking(db, flight_number="6HUNB", **when)
    db.execute("UPDATE segment SET status = 'cancelled' WHERE flight_id = %s", (unbooked,))
    db.commit()
    for flight_id in (refunded, returning, unbooked):
        assert cancel(api, flight_id).status_code == 404
    assert suppliers.requests == []


def test_a_past_flight_id_is_404_and_calls_nobody(api, db, suppliers):
    flight_id = add_flight_with_booking(db, scheduled_time=NOW - timedelta(days=1))
    response = cancel(api, flight_id)
    assert response.status_code == 404
    check_page_headers(response)
    assert suppliers.requests == []


@pytest.mark.parametrize(
    "respond",
    [
        lambda request: (_ for _ in ()).throw(httpx2.ConnectError("SECRET-UPSTREAM http://127.0.0.1:8001")),
        lambda request: httpx2.Response(500, text="SECRET-UPSTREAM body"),
        lambda request: httpx2.Response(502, json={"error": {"message": "SECRET-UPSTREAM"}}),
        lambda request: httpx2.Response(200, text="SECRET-UPSTREAM not json"),
        lambda request: httpx2.Response(200, json={"trips_answer": "SECRET-UPSTREAM"}),
        lambda request: httpx2.Response(200, json=["SECRET-UPSTREAM"]),
    ],
    ids=["unreachable", "500", "502", "not-json", "unknown-answer", "not-an-object"],
)
def test_a_failure_gives_a_502_page_with_nothing_from_upstream(api, db, suppliers, respond):
    suppliers.respond = respond
    flight_id = add_flight_with_booking(db, **in_days(10))
    response = cancel(api, flight_id)
    assert response.status_code == 502
    check_page_headers(response)
    for text in ("SECRET-UPSTREAM", "127.0.0.1", "test-internal-key", "test-webhook-key"):
        assert text not in response.text
    assert 'href="/demo"' in response.text  # the way back


@pytest.mark.parametrize("site", ["cross-site", "same-site", "none"])
def test_a_request_from_another_site_is_refused(api, db, suppliers, site):
    flight_id = add_flight_with_booking(db, **in_days(10))
    response = cancel(api, flight_id, **{"Sec-Fetch-Site": site})
    assert response.status_code == 403
    check_page_headers(response)
    assert suppliers.requests == []


def test_a_request_from_the_same_origin_or_with_no_header_is_allowed(api, db, suppliers):
    flight_id = add_flight_with_booking(db, **in_days(10))
    assert cancel(api, flight_id, **{"Sec-Fetch-Site": "same-origin"}).status_code == 303
    assert cancel(api, flight_id).status_code == 303
    assert len(suppliers.requests) == 2


# ---------- the cases table ----------


def add_notification(db, case_id, body):
    db.execute("INSERT INTO notification (case_id, channel, body) VALUES (%s, 'email', %s)", (case_id, body))
    db.commit()


def test_the_cases_table_shows_the_case_its_offers_and_its_notification(api, db):
    alt = {
        "flight_number": "6H900",
        "scheduled_time": NOW + timedelta(days=4),
        "expires_at": NOW + timedelta(days=1),
        "compensation": "1530.00",
        "hold_id": "17",
    }
    case = add_offered_case(db, token=TOKEN, alternatives=(alt,), refund=("3060.00", "0.00"))
    add_notification(db, case.case_id, "Your flight was cancelled.\nChoose here: LINK")
    html = api.get("/demo").text
    assert re.search(rf'class="case-id">{case.case_id}<', html)
    assert "OFFERED" in html
    assert "6H900" in html and "hold 17" in html
    assert "1,530.00 NIS" in html and "3,060.00 NIS" in html and "none owed" in html
    assert "Your flight was cancelled." in html and "Choose here: LINK" in html
    assert f'href="http://127.0.0.1:8000/offers/{TOKEN}"' in html


def test_the_link_is_built_from_public_base_url(api, db, monkeypatch):
    add_offered_case(db, token=TOKEN, refund=("3060.00", "0.00"))
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://127.0.0.1:8123/")
    get_settings.cache_clear()
    assert f'href="http://127.0.0.1:8123/offers/{TOKEN}"' in api.get("/demo").text


def test_a_case_without_a_token_has_no_link(api, db):
    add_case(db, status="OPEN")
    html = api.get("/demo").text
    assert "OPEN" in html and "/offers/" not in html


def test_a_token_of_the_wrong_shape_gets_no_link(api, db):
    case = add_offered_case(db, token='bad"><b>token')
    html = api.get("/demo").text
    assert str(case.case_id) in html
    assert "/offers/" not in html and "bad" not in html


def test_201_cases_show_the_200_newest(api, db):
    for i in range(1, 202):
        add_offered_case(db, status="CONTACT", cancelled_flight_number=f"C{i:03d}")
    html = api.get("/demo").text
    ids = re.findall(r'class="case-id">(\d+)<', html)
    assert len(ids) == 200
    assert ids[0] == "201" and "1" not in ids  # newest first, the oldest is cut


# ---------- safety ----------


def test_hostile_text_is_escaped_in_both_tables(api, db):
    hostile = '<script>alert(1)</script>'
    add_flight_with_booking(db, flight_number=hostile, **in_days(10))
    alt = {
        "flight_number": '"><img src=x onerror=1>',
        "scheduled_time": NOW + timedelta(days=4),
        "expires_at": NOW + timedelta(days=1),
        "compensation": "0.00",
    }
    case = add_offered_case(db, token=TOKEN, alternatives=(alt,), cancelled_flight_number="<b>x</b>")
    add_notification(db, case.case_id, "<script>steal()</script> & \"quoted\"")
    html = api.get("/demo").text
    for raw in ("<script>", "<img src=x", "<b>x</b>"):
        assert raw not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "&lt;script&gt;steal()&lt;/script&gt; &amp; &#34;quoted&#34;" in html


def test_the_page_writes_nothing(api, db):
    add_flight_with_booking(db, **in_days(10))
    add_offered_case(db, token=TOKEN, refund=("3060.00", "0.00"))
    before = {table: count_rows(db, table) for table in TABLES}
    assert api.get("/demo").status_code == 200
    assert {table: count_rows(db, table) for table in TABLES} == before


def test_load_demo_leaves_the_connection_read_only(db):
    load_demo(db, NOW)
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        db.execute("DELETE FROM flight")
    db.rollback()


def test_no_token_and_no_key_reaches_the_log(api, db, suppliers, caplog):
    case = add_offered_case(db, token=TOKEN, refund=("3060.00", "0.00"))
    flight_id = add_flight_with_booking(db, flight_number="6H777", **in_days(10))
    with caplog.at_level(logging.DEBUG):
        api.get("/demo")
        assert cancel(api, flight_id).status_code == 303
    log = caplog.text
    assert f"demo cancel flight={flight_id} result=accepted" in log
    for secret in (TOKEN, "test-internal-key", "test-webhook-key", "127.0.0.1:8001"):
        assert secret not in log
    assert case.token == TOKEN
