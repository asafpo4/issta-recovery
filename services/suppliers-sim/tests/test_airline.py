"""The airline cancels a flight and tells trips-service. trips-service is a mock (httpx2.MockTransport)."""

import json
import logging
from datetime import datetime, timezone

import httpx2
import pytest

from app.airline import get_http_client, get_now
from app.main import app as fastapi_app
from helpers import FLIGHT_TIME, TRIPS_WEBHOOK_URL, WEBHOOK_KEY, block, get_block, hold_seats

ERROR_KEYS = {"code", "message", "details", "request_id"}
NOTICE_1 = datetime(2026, 12, 2, 10, 15, tzinfo=timezone.utc)
NOTICE_2 = datetime(2026, 12, 2, 11, 45, tzinfo=timezone.utc)
CANCEL = {"flight_number": "6H123", "direction": "D", "scheduled_time": FLIGHT_TIME}


class FakeTrips:
    """Plays trips-service: records every request and answers what the test says."""

    def __init__(self):
        self.requests = []
        self.status = 202
        self.body = {"status": "accepted"}
        self.down = False

    def __call__(self, request):
        self.requests.append(request)
        if self.down:
            raise httpx2.ConnectError("refused", request=request)
        return httpx2.Response(self.status, json=self.body)

    def sent_bodies(self):
        return [json.loads(r.content) for r in self.requests]


class Clock:
    """A clock the test can move."""

    def __init__(self, now):
        self.now = now


@pytest.fixture
def trips():
    fake = FakeTrips()
    fastapi_app.dependency_overrides[get_http_client] = lambda: httpx2.Client(transport=httpx2.MockTransport(fake))
    yield fake
    fastapi_app.dependency_overrides.pop(get_http_client, None)


@pytest.fixture
def clock():
    fake = Clock(NOTICE_1)
    fastapi_app.dependency_overrides[get_now] = lambda: fake.now
    yield fake
    fastapi_app.dependency_overrides.pop(get_now, None)


@pytest.fixture
def flight(client, trips, clock):
    """One block (total 20, sold 7) on 6H123, with a fake trips-service and a fixed clock."""
    client.put("/seat-blocks", json={"blocks": [block(total=20, sold=7)]})
    return client


def cancelled_at(db):
    return db.execute("SELECT cancelled_at FROM seat_block").fetchone()[0]


# --- the webhook that is sent ---


def test_webhook_follows_the_contract(flight, trips):
    flight.post("/airline/cancellations", json=CANCEL)

    assert len(trips.requests) == 1
    request = trips.requests[0]
    assert request.method == "POST"
    assert str(request.url) == TRIPS_WEBHOOK_URL
    assert request.headers["X-Webhook-Key"] == WEBHOOK_KEY
    assert request.headers["Content-Type"] == "application/json"
    assert trips.sent_bodies()[0] == {
        "type": "CNL",
        "flight_number": "6H123",
        "direction": "D",
        "scheduled_time": "2026-12-08T08:30:00Z",
        "notice_at": "2026-12-02T10:15:00Z",
    }


def test_scheduled_time_in_israel_offset_is_sent_in_utc(flight, trips):
    flight.post("/airline/cancellations", json={**CANCEL, "scheduled_time": "2026-12-08T10:30:00+02:00"})

    assert trips.sent_bodies()[0]["scheduled_time"] == "2026-12-08T08:30:00Z"


@pytest.mark.parametrize(
    ("status", "answer"),
    [(202, "accepted"), (200, "duplicate"), (200, "ignored")],
)
def test_success_answers_of_trips_are_passed_on(flight, trips, status, answer):
    trips.status, trips.body = status, {"status": answer}

    response = flight.post("/airline/cancellations", json=CANCEL)

    assert response.status_code == 200
    assert response.json() == {
        "flight_number": "6H123",
        "direction": "D",
        "scheduled_time": "2026-12-08T08:30:00Z",
        "notice_at": "2026-12-02T10:15:00Z",
        "trips_answer": answer,
    }


# --- the request id ---


def test_request_id_of_the_caller_is_forwarded(flight, trips):
    response = flight.post("/airline/cancellations", json=CANCEL, headers={"X-Request-ID": "req-42"})

    assert trips.requests[0].headers["X-Request-ID"] == "req-42"
    assert response.status_code == 200


def test_new_request_id_is_forwarded_when_the_caller_sent_none(flight, trips):
    flight.post("/airline/cancellations", json=CANCEL)

    assert trips.requests[0].headers["X-Request-ID"]


def test_request_id_is_in_the_error_when_trips_fails(flight, trips):
    trips.down = True

    response = flight.post("/airline/cancellations", json=CANCEL, headers={"X-Request-ID": "req-43"})

    assert response.json()["error"]["request_id"] == "req-43"
    assert trips.requests[0].headers["X-Request-ID"] == "req-43"


# --- checks before anything is sent ---


def test_unknown_flight_is_404_and_nothing_is_sent(flight, trips):
    response = flight.post("/airline/cancellations", json={**CANCEL, "flight_number": "6H999"})

    assert response.status_code == 404
    assert set(response.json()["error"]) == ERROR_KEYS
    assert trips.requests == []


def test_naive_time_is_422_and_nothing_is_sent(flight, trips):
    response = flight.post("/airline/cancellations", json={**CANCEL, "scheduled_time": "2026-12-08T08:30:00"})

    assert response.status_code == 422
    assert set(response.json()["error"]) == ERROR_KEYS
    assert trips.requests == []


def test_bad_direction_is_422(flight, trips):
    response = flight.post("/airline/cancellations", json={**CANCEL, "direction": "X"})

    assert response.status_code == 422
    assert trips.requests == []


# --- trips-service is down or answers an error ---


def test_trips_down_is_502_in_the_error_shape_and_the_cancel_is_saved(flight, trips, db):
    trips.down = True

    response = flight.post("/airline/cancellations", json=CANCEL)

    assert response.status_code == 502
    error = response.json()["error"]
    assert set(error) == ERROR_KEYS
    assert error["code"] == "bad_gateway"
    assert "could not be reached" in error["message"]
    assert error["request_id"]
    assert cancelled_at(db) == NOTICE_1  # saved before the HTTP call, not undone


@pytest.mark.parametrize("status", [401, 422, 500])
def test_trips_error_answer_is_502_with_the_upstream_status(flight, trips, status):
    trips.status, trips.body = status, {"error": {"code": "x"}}

    response = flight.post("/airline/cancellations", json=CANCEL)

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "bad_gateway"
    assert str(status) in response.json()["error"]["message"]


def test_trips_answer_without_a_status_word_is_502(flight, trips):
    trips.status, trips.body = 200, {"something": "else"}

    response = flight.post("/airline/cancellations", json=CANCEL)

    assert response.status_code == 502


# --- sending twice is safe ---


def test_sending_twice_keeps_the_first_notice_moment(flight, trips, clock, db):
    first = flight.post("/airline/cancellations", json=CANCEL)
    clock.now = NOTICE_2
    trips.status, trips.body = 200, {"status": "duplicate"}

    second = flight.post("/airline/cancellations", json=CANCEL)

    assert first.json()["notice_at"] == second.json()["notice_at"] == "2026-12-02T10:15:00Z"
    assert trips.sent_bodies()[0] == trips.sent_bodies()[1]
    assert cancelled_at(db) == NOTICE_1


def test_retry_after_a_failure_works_and_uses_the_same_notice_moment(flight, trips, clock):
    trips.down = True
    failed = flight.post("/airline/cancellations", json=CANCEL)
    trips.down = False
    clock.now = NOTICE_2

    retry = flight.post("/airline/cancellations", json=CANCEL)

    assert failed.status_code == 502
    assert retry.status_code == 200
    assert retry.json()["notice_at"] == "2026-12-02T10:15:00Z"


# --- the key stays secret ---


def test_key_is_never_in_an_answer_or_a_log(flight, trips, caplog):
    caplog.set_level(logging.DEBUG)
    ok = flight.post("/airline/cancellations", json=CANCEL)
    trips.down = True
    failed = flight.post("/airline/cancellations", json=CANCEL)

    assert WEBHOOK_KEY not in ok.text
    assert WEBHOOK_KEY not in failed.text
    assert WEBHOOK_KEY not in caplog.text


# --- the seat block of a cancelled flight ---


def test_cancelled_block_shows_no_free_seats(flight):
    before = get_block(flight).json()
    flight.post("/airline/cancellations", json=CANCEL)

    after = get_block(flight).json()

    assert before["cancelled"] is False
    assert before["free"] == 13
    assert after["cancelled"] is True
    assert after["free"] == 0
    assert (after["total"], after["sold"], after["held"]) == (20, 7, 0)  # the numbers themselves are unchanged


def test_hold_on_a_cancelled_flight_is_409_and_takes_nothing(flight, db):
    flight.post("/airline/cancellations", json=CANCEL)

    response = hold_seats(flight, 2)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"
    assert db.execute("SELECT count(*) FROM seat_hold").fetchone()[0] == 0
    assert db.execute("SELECT held FROM seat_block").fetchone()[0] == 0


def test_seed_put_keeps_the_cancel(flight, db):
    flight.post("/airline/cancellations", json=CANCEL)

    flight.put("/seat-blocks", json={"blocks": [block(total=25, sold=9)]})

    assert cancelled_at(db) == NOTICE_1
    assert get_block(flight).json()["cancelled"] is True
