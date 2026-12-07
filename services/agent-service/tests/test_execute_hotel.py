"""The saga's last step: set the hotel reservation (step 17.5). Mock transport, no network."""

import json

import httpx2
import pytest
from fastapi.testclient import TestClient

from app.main import app

KEY = {"X-Internal-Key": "test-internal-key-0123456789"}
TARGET = {"booking_id": 5, "check_in": "2026-12-23", "check_out": "2026-12-27", "late_arrival": True, "cancelled": False}
BODY = {"case_id": 7, "confirm_hold_id": 12, "release_hold_ids": [13], "hotel": TARGET}


class Supplier:
    """Answers the hold calls like suppliers-sim. `fail` is a path part that answers 500."""

    def __init__(self, fail=None, confirm_status=200):
        self.calls, self.fail, self.confirm_status = [], fail, confirm_status
        self.reservation = None
        self.client = httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(self.handle))

    def handle(self, request):
        path = request.url.path
        self.calls.append((request.method, path))
        if self.fail and self.fail in path:
            return httpx2.Response(500)
        if request.method == "PUT":
            self.reservation = json.loads(request.content)
            return httpx2.Response(200, json={})
        _, _, hold_id, action = path.split("/")
        if action == "confirm" and self.confirm_status != 200:
            return httpx2.Response(self.confirm_status)
        return httpx2.Response(200, json={
            "id": int(hold_id), "case_id": "7", "flight_number": "9002", "direction": "D",
            "scheduled_time": "2026-12-22T12:00:00Z", "passengers": 2,
            "status": "CONFIRMED" if action == "confirm" else "RELEASED",
            "created_at": "2026-12-07T09:00:00Z", "expires_at": "2026-12-08T09:00:00Z"})


@pytest.fixture
def execute():
    def run(supplier, body=BODY):
        app.state.suppliers_client = supplier.client
        return TestClient(app, raise_server_exceptions=False).post("/internal/execute", json=body, headers=KEY)

    yield run
    app.state.suppliers_client = None


CONFIRM, RELEASE = ("POST", "/seat-holds/12/confirm"), ("POST", "/seat-holds/13/release")
HOTEL = ("PUT", "/hotel-reservations/5")


def test_the_seat_is_confirmed_before_the_hotel_changes(execute):
    supplier = Supplier()

    response = execute(supplier)

    assert response.json() == {"status": "done", "confirmed": 12, "released": [13]}
    assert supplier.calls == [CONFIRM, RELEASE, HOTEL]
    assert supplier.reservation == {k: v for k, v in TARGET.items() if k != "booking_id"}


def test_a_repeat_sends_the_same_state(execute):
    supplier = Supplier()
    execute(supplier)
    first = supplier.reservation

    assert execute(supplier).status_code == 200
    assert supplier.reservation == first


def test_a_refund_with_no_holds_still_changes_the_hotel(execute):
    supplier = Supplier()

    response = execute(supplier, {**BODY, "confirm_hold_id": None, "release_hold_ids": []})

    assert response.status_code == 200
    assert supplier.calls == [HOTEL]


def test_without_a_hotel_no_reservation_is_called(execute):
    supplier = Supplier()

    execute(supplier, {k: v for k, v in BODY.items() if k != "hotel"})

    assert supplier.calls == [CONFIRM, RELEASE]


@pytest.mark.parametrize("status, answer", [(409, 409), (500, 502)])
def test_a_failed_confirm_leaves_the_hotel_alone(execute, status, answer):
    supplier = Supplier(confirm_status=status)

    assert execute(supplier).status_code == answer
    assert supplier.calls == [CONFIRM]


def test_a_failed_hotel_change_says_the_seat_is_confirmed(execute):
    response = execute(Supplier(fail="hotel-reservations"))

    assert response.status_code == 502
    assert response.json()["error"]["details"] == {
        "confirmed": 12, "released": [13], "failed_releases": 0, "hotel_failed": True}


def test_a_failed_release_still_changes_the_hotel(execute):
    supplier = Supplier(fail="13/release")

    response = execute(supplier)

    assert response.status_code == 502
    assert "hotel_failed" not in response.json()["error"]["details"]
    assert supplier.calls[-1] == HOTEL


def test_nothing_at_all_to_do_is_still_refused(execute):
    body = {"case_id": 7, "confirm_hold_id": None, "release_hold_ids": []}

    assert execute(Supplier(), body).status_code == 422
