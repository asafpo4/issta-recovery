"""The demo page lists the return legs too (in the same list, with their own mark), and a return flight can be
cancelled or delayed.

The suppliers-sim client is a fake on a MockTransport and the queue is moto: no network, no AWS."""

import json
import re
from datetime import datetime, timedelta, timezone

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from app import queue
from app.config import get_settings
from app.demo import MAX_ROWS, get_demo_client
from app.internal import get_now
from app.main import app
from app.webhooks import get_db, get_sqs
from tests.helpers import add_flight_with_booking, count_rows, new_connection
from tests.test_demo import NOW, FakeSuppliers, flight_ids, in_days

FORM = {"content-type": "application/x-www-form-urlencoded"}
WEBHOOK_KEY = "test-webhook-key-0123456789"  # the value of tests/conftest.py


@pytest.fixture(autouse=True)
def empty_queue_url_cache():
    queue.clear_queue_url_cache()
    yield
    queue.clear_queue_url_cache()


@pytest.fixture
def suppliers():
    return FakeSuppliers()


@pytest.fixture
def sqs():
    with mock_aws():
        yield boto3.client("sqs", region_name="us-east-1")


@pytest.fixture
def api(db, database_url, test_schema, suppliers, sqs):
    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_now] = lambda: NOW
    app.dependency_overrides[get_demo_client] = lambda: suppliers.client
    app.dependency_overrides[get_sqs] = lambda: sqs
    yield TestClient(app)
    app.dependency_overrides.clear()


def add_return(db, number="6HRET", **more):
    # A return flight arrives at Ben Gurion: direction A.
    more.setdefault("scheduled_time", NOW + timedelta(days=12))
    return add_flight_with_booking(db, flight_number=number, direction="A", leg="return", **more)


def post(api, path, flight_id, **extra):
    body = "&".join([f"flight_id={flight_id}", *(f"{k}={v}" for k, v in extra.items())])
    return api.post(path, content=body, headers=FORM, follow_redirects=False)


def rows(html: str) -> list[str]:
    """The flight rows of the page, in page order."""
    return re.findall(r'<div class="flight">.*?</form>', html, flags=re.S)


def numbers(html: str, mark: str) -> list[str]:
    """The flight numbers of the rows with this direction mark, in page order."""
    return [re.search(r'class="number">([^<]*)<', row).group(1) for row in rows(html) if mark in row]


# ---------- the page lists both directions ----------


def test_the_page_lists_outbound_and_return_flights_with_their_own_mark(api, db):
    add_flight_with_booking(db, flight_number="6HOUT", **in_days(3))
    add_return(db, "6HRET")
    html = api.get("/demo").text
    assert numbers(html, "↗") == ["6HOUT"]
    assert numbers(html, "↘") == ["6HRET"]


def test_every_row_says_its_leg_to_a_screen_reader(api, db):
    add_flight_with_booking(db, flight_number="6HOUT", **in_days(3))
    add_return(db, "6HRET")
    outbound, returns = rows(api.get("/demo").text)
    assert "Outbound flight" in outbound and "Return flight" not in outbound
    assert "Return flight" in returns and "Outbound flight" not in returns


def test_a_return_row_shows_the_destination_and_both_buttons(api, db):
    flight_id = add_return(db, "6HRET")
    (row,) = rows(api.get("/demo").text)
    assert '<span class="city">TLV</span>' in row  # the city it arrives from
    assert 'action="/demo/cancel"' in row and "Cancel" in row
    assert 'formaction="/demo/delay"' in row  # the delay buttons are on the return rows too
    assert flight_ids(row) == [flight_id]


def test_a_page_with_no_flights_says_so(api):
    html = api.get("/demo").text
    assert "No flights." in html and rows(html) == []


def test_the_return_flights_are_in_time_order(api, db):
    add_return(db, "6HLATE", scheduled_time=NOW + timedelta(days=11))
    add_return(db, "6HSOON", scheduled_time=NOW + timedelta(days=4))
    assert numbers(api.get("/demo").text, "↘") == ["6HSOON", "6HLATE"]


def test_the_scenario_return_flight_9004_is_listed_even_past_the_row_limit(api, db, monkeypatch):
    monkeypatch.setattr("app.demo.MAX_ROWS", 3)
    for n in range(5):
        add_return(db, f"6HR{n}", scheduled_time=NOW + timedelta(days=4, hours=n))
    add_return(db, "9004", scheduled_time=NOW + timedelta(days=30))
    assert numbers(api.get("/demo").text, "↘") == ["6HR0", "6HR1", "9004"]  # by time, so it is last


def test_only_active_confirmed_future_return_flights_are_listed(api, db):
    when = in_days(5)
    add_return(db, "6HROK", **when)
    add_return(db, "6HRREF", booking_status="REFUNDED", **when)
    add_return(db, "6HRPAST", scheduled_time=NOW - timedelta(days=1))
    cancelled = add_return(db, "6HRCAN", **when)
    db.execute("UPDATE segment SET status = 'cancelled' WHERE flight_id = %s", (cancelled,))
    db.commit()
    assert numbers(api.get("/demo").text, "↘") == ["6HROK"]


def test_the_page_shows_no_traveler_data_for_either_direction(api, db):
    add_flight_with_booking(db, flight_number="6HOUT", **in_days(3))
    add_return(db, "6HRET")
    html = api.get("/demo").text
    for personal in ("Test Traveler", "traveler@example.com"):
        assert personal not in html


# ---------- the row limit ----------


def test_return_flights_are_not_pushed_out_by_a_full_outbound_group(api, db):
    # 201 outbound flights soon, one return flight later: the outbound group is full, the return one still shows.
    for i in range(1, MAX_ROWS + 2):
        add_flight_with_booking(db, flight_number=f"N{i:03d}", scheduled_time=NOW + timedelta(hours=i))
    add_return(db, "6HRET", scheduled_time=NOW + timedelta(days=11))
    html = api.get("/demo").text
    assert len(numbers(html, "↗")) == MAX_ROWS
    assert numbers(html, "↘") == ["6HRET"]


def test_each_group_has_its_own_row_limit(api, db):
    add_flight_with_booking(db, flight_number="6HOUT", **in_days(1))
    for i in range(1, MAX_ROWS + 2):
        add_return(db, f"R{i:03d}", scheduled_time=NOW + timedelta(hours=i))
    html = api.get("/demo").text
    assert numbers(html, "↗") == ["6HOUT"]
    returns = numbers(html, "↘")
    assert len(returns) == MAX_ROWS and "R200" in returns and "R201" not in returns


# ---------- cancel and delay of a return flight ----------


def test_cancelling_a_return_flight_asks_the_airline_with_direction_A(api, db, suppliers):
    flight_id = add_return(db, "6HRET")
    response = post(api, "/demo/cancel", flight_id)
    assert response.status_code == 303 and response.headers["location"] == "/demo"
    assert suppliers.requests[0].url.path == "/airline/cancellations"
    assert suppliers.body() == {
        "flight_number": "6HRET",
        "direction": "A",
        "scheduled_time": (NOW + timedelta(days=12)).isoformat().replace("+00:00", "Z"),
    }


def test_delaying_a_return_flight_asks_the_airline_for_the_new_time(api, db, suppliers):
    flight_id = add_return(db, "6HRET")
    response = post(api, "/demo/delay", flight_id, minutes=180)
    assert response.status_code == 303
    assert suppliers.requests[0].url.path == "/airline/delays"
    body = suppliers.body()
    assert body["direction"] == "A"
    assert body["new_time"] == (NOW + timedelta(days=12, hours=3)).isoformat().replace("+00:00", "Z")


def test_the_cancel_of_a_return_flight_ends_in_a_case_of_the_return_leg(api, db, suppliers, sqs):
    # Hop 1: the page asks suppliers-sim. Hop 2: suppliers-sim (here: the test) posts what it received to the
    # webhook. The job on the queue then has a case with leg "return": the agent's situation is the return one,
    # which is the one that cites section 3(b)(2) (the agent tests cover the wording).
    flight_id = add_return(db, "6HRET")
    post(api, "/demo/cancel", flight_id)
    sent = suppliers.body()
    notice = {"type": "CNL", **sent, "notice_at": NOW.isoformat().replace("+00:00", "Z")}

    response = api.post("/webhooks/airline", json=notice, headers={"X-Webhook-Key": WEBHOOK_KEY})

    assert response.status_code == 202
    url = queue.queue_url(sqs, get_settings())
    messages = sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10).get("Messages", [])
    jobs = [json.loads(m["Body"]) for m in messages]
    assert len(jobs) == 1
    assert jobs[0]["flight"]["direction"] == "A" and jobs[0]["type"] == "CANCELLED"
    assert [case["leg"] for case in jobs[0]["cases"]] == ["return"]
    assert count_rows(db, "case_") == 1


# ---------- what still cannot be cancelled ----------


def test_a_return_flight_that_is_not_listed_still_cannot_be_cancelled(api, db, suppliers):
    when = in_days(5)
    refunded = add_return(db, "6HRREF", booking_status="REFUNDED", **when)
    past = add_return(db, "6HRPAST", scheduled_time=NOW - timedelta(days=1))
    cancelled = add_return(db, "6HRCAN", **when)
    db.execute("UPDATE segment SET status = 'cancelled' WHERE flight_id = %s", (cancelled,))
    db.commit()
    for flight_id in (refunded, past, cancelled, 999_999):
        assert post(api, "/demo/cancel", flight_id).status_code == 404
        assert post(api, "/demo/delay", flight_id, minutes=180).status_code == 404
    assert suppliers.requests == []


def test_a_flight_id_is_found_in_the_return_group_only_for_a_return_leg(api, db, suppliers):
    # A flight with an outbound leg is found in the outbound group, one with a return leg in the return group.
    out_id = add_flight_with_booking(db, flight_number="6HOUT", **in_days(3))
    ret_id = add_return(db, "6HRET")
    assert post(api, "/demo/cancel", out_id).status_code == 303
    assert post(api, "/demo/cancel", ret_id).status_code == 303
    assert [r.url.path for r in suppliers.requests] == ["/airline/cancellations"] * 2
    assert [suppliers.body(i)["direction"] for i in (0, 1)] == ["D", "A"]


def test_the_leg_labels_never_come_from_the_request():
    # The label is chosen by the query's leg, not by anything posted: a plain sanity check of the constants.
    from app.demo import LEG_LABELS

    assert set(LEG_LABELS) == {"outbound", "return"}
    assert re.fullmatch(r"[A-Za-z ]+", LEG_LABELS["return"])
