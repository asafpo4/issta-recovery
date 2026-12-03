"""POST /internal/execute: key, validation, status codes and answer shape. Mock transport, no network."""

import logging

import httpx2
import pytest
from fastapi.testclient import TestClient

from app.main import app
from test_saga import CASE, SECRET, Supplier

KEY = {"X-Internal-Key": "test-internal-key-0123456789"}
GOOD = {"case_id": CASE, "confirm_hold_id": 12, "release_hold_ids": [13]}


@pytest.fixture
def api():
    # No "with": the lifespan does not run, so no consumer starts and no queue is needed.
    def build(supplier):
        app.state.suppliers_client = supplier.client
        return TestClient(app, raise_server_exceptions=False)

    yield build
    app.state.suppliers_client = None


def test_success_answers_200_done_with_the_ids(api):
    supplier = Supplier()

    response = api(supplier).post("/internal/execute", json=GOOD, headers={**KEY, "X-Request-ID": "x7"})

    assert response.status_code == 200
    assert response.json() == {"status": "done", "confirmed": 12, "released": [13]}
    assert supplier.paths == ["/seat-holds/12/confirm", "/seat-holds/13/release"]
    assert {rid for _, rid in supplier.calls} == {"x7"}


def test_a_refund_choice_answers_confirmed_null(api):
    supplier = Supplier()

    response = api(supplier).post("/internal/execute", json={**GOOD, "confirm_hold_id": None, "release_hold_ids": [13, 14]}, headers=KEY)

    assert response.json() == {"status": "done", "confirmed": None, "released": [13, 14]}


def test_a_repeat_gives_the_same_answer(api):
    client = api(Supplier())

    first = client.post("/internal/execute", json=GOOD, headers=KEY)
    second = client.post("/internal/execute", json=GOOD, headers=KEY)

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()


@pytest.mark.parametrize("headers", [{}, {"X-Internal-Key": ""}, {"X-Internal-Key": "wrong-key-0123456789"}])
def test_missing_or_wrong_key_is_401_and_nothing_is_called(api, headers):
    supplier = Supplier()

    response = api(supplier).post("/internal/execute", json=GOOD, headers=headers)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert "test-internal-key" not in response.text
    assert supplier.calls == []


def test_the_key_is_checked_before_the_body(api):
    response = api(Supplier()).post("/internal/execute", json={"bad": 1})

    assert response.status_code == 401


def test_malformed_json_is_422(api):
    response = api(Supplier()).post("/internal/execute", content=b"{not json", headers={**KEY, "Content-Type": "application/json"})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


@pytest.mark.parametrize(
    "data",
    [
        {"case_id": CASE, "confirm_hold_id": None, "release_hold_ids": []},
        {"case_id": CASE, "confirm_hold_id": 12, "release_hold_ids": [12]},
        {"case_id": CASE, "confirm_hold_id": None, "release_hold_ids": [1, 2, 3]},
        {"case_id": CASE, "confirm_hold_id": 12.0, "release_hold_ids": []},
        {"case_id": CASE, "confirm_hold_id": True, "release_hold_ids": []},
        {**GOOD, "extra": 1},
    ],
)
def test_bad_bodies_are_422_and_nothing_is_called(api, data):
    supplier = Supplier()

    response = api(supplier).post("/internal/execute", json=data, headers=KEY)

    assert response.status_code == 422
    assert supplier.calls == []


def test_confirm_409_answers_409_conflict_and_releases_nothing(api):
    supplier = Supplier(fail={"/seat-holds/12/confirm": 409})

    response = api(supplier).post("/internal/execute", json=GOOD, headers={**KEY, "X-Request-ID": "x7"})

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "conflict"
    assert error["request_id"] == "x7"
    assert supplier.paths == ["/seat-holds/12/confirm"]
    assert SECRET not in response.text


@pytest.mark.parametrize("failure", [404, 500, httpx2.ConnectError("http://127.0.0.1:8001/secret-path")])
def test_confirm_404_or_supplier_down_answers_502_and_releases_nothing(api, failure):
    supplier = Supplier(fail={"/seat-holds/12/confirm": failure})

    response = api(supplier).post("/internal/execute", json=GOOD, headers=KEY)

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "bad_gateway"
    assert supplier.paths == ["/seat-holds/12/confirm"]
    assert SECRET not in response.text
    assert "127.0.0.1" not in response.text


def test_a_failed_release_answers_502_with_counts_and_tries_all(api):
    supplier = Supplier(fail={"/seat-holds/13/release": 500})

    response = api(supplier).post("/internal/execute", json={**GOOD, "release_hold_ids": [13, 14]}, headers=KEY)

    assert response.status_code == 502
    error = response.json()["error"]
    assert error["code"] == "bad_gateway"
    assert error["details"] == {"confirmed": 12, "released": [14], "failed_releases": 1}
    assert supplier.paths == ["/seat-holds/12/confirm", "/seat-holds/13/release", "/seat-holds/14/release"]


def test_a_release_409_is_also_a_failed_release(api):
    supplier = Supplier(fail={"/seat-holds/13/release": 409})

    response = api(supplier).post("/internal/execute", json=GOOD, headers=KEY)

    assert response.status_code == 502
    assert response.json()["error"]["details"]["failed_releases"] == 1


def test_a_hold_of_another_case_answers_502(api):
    # The marker is long and has letters that are not hex, so it cannot appear by chance in the random request id.
    marker = "other-case-marker"
    response = api(Supplier(case_id=marker)).post("/internal/execute", json=GOOD, headers=KEY)

    assert response.status_code == 502
    assert marker not in response.text


def test_no_key_url_or_body_in_any_log_line(api, caplog):
    supplier = Supplier(fail={"/seat-holds/13/release": 500})
    with caplog.at_level(logging.DEBUG):
        api(supplier).post("/internal/execute", json=GOOD, headers=KEY)
        api(Supplier(fail={"/seat-holds/12/confirm": 409})).post("/internal/execute", json=GOOD, headers=KEY)
        api(supplier).post("/internal/execute", json=GOOD, headers={"X-Internal-Key": "wrong-key-0123456789"})

    text = "\n".join(record.getMessage() for record in caplog.records)
    for forbidden in (SECRET, "127.0.0.1", "test-internal-key", "wrong-key"):
        assert forbidden not in text
