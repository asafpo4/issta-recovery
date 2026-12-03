"""The saga that runs the traveler's choice: confirm first, then release. Mock transport, no network."""

import logging

import httpx2
import pytest
from pydantic import ValidationError

from app.saga import ExecuteBody, SagaResult, execute_choice
from app.suppliers import HoldConflict, SupplierError
from helpers import hold_json

CASE = 7
SECRET = "SECRET-BODY-TEXT"


class Supplier:
    """A fake suppliers-sim. `fail` maps a path to a status or an exception to raise; the rest answer 200."""

    def __init__(self, fail=None, case_id=str(CASE)):
        self.calls = []
        self.fail = fail or {}
        self.case_id = case_id
        self.client = httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(self.handle))

    def handle(self, request):
        self.calls.append((request.url.path, request.headers.get("X-Request-ID")))
        outcome = self.fail.get(request.url.path)
        if isinstance(outcome, Exception):
            raise outcome
        if outcome is not None:
            return httpx2.Response(outcome, content=SECRET)
        _, _, hold_id, action = request.url.path.split("/")
        status = "CONFIRMED" if action == "confirm" else "RELEASED"
        return httpx2.Response(200, json=hold_json(id=int(hold_id), case_id=self.case_id, status=status))

    @property
    def paths(self):
        return [path for path, _ in self.calls]


def body(confirm=12, release=(13,), case_id=CASE):
    return ExecuteBody(case_id=case_id, confirm_hold_id=confirm, release_hold_ids=list(release))


def test_confirm_comes_before_every_release_and_the_request_id_is_forwarded():
    supplier = Supplier()

    result = execute_choice(supplier.client, body(confirm=12, release=(13, 14)), "x7")

    assert supplier.paths == ["/seat-holds/12/confirm", "/seat-holds/13/release", "/seat-holds/14/release"]
    assert {rid for _, rid in supplier.calls} == {"x7"}
    assert result == SagaResult(confirmed=12, released=(13, 14), failed_releases=0)


def test_refund_choice_has_no_confirm_and_only_releases():
    supplier = Supplier()

    result = execute_choice(supplier.client, body(confirm=None, release=(13, 14)), "x7")

    assert supplier.paths == ["/seat-holds/13/release", "/seat-holds/14/release"]
    assert result == SagaResult(confirmed=None, released=(13, 14), failed_releases=0)


def test_a_repeat_gives_the_same_result():
    supplier = Supplier()

    first = execute_choice(supplier.client, body(), "x7")
    second = execute_choice(supplier.client, body(), "x7")

    assert first == second
    assert supplier.paths == ["/seat-holds/12/confirm", "/seat-holds/13/release"] * 2


def test_confirm_409_raises_hold_conflict_and_nothing_is_released():
    supplier = Supplier(fail={"/seat-holds/12/confirm": 409})

    with pytest.raises(HoldConflict):
        execute_choice(supplier.client, body(), "x7")

    assert supplier.paths == ["/seat-holds/12/confirm"]


@pytest.mark.parametrize("failure", [404, 500, httpx2.ConnectError("down"), httpx2.ReadTimeout("slow")])
def test_confirm_404_or_supplier_trouble_raises_supplier_error_and_nothing_is_released(failure):
    supplier = Supplier(fail={"/seat-holds/12/confirm": failure})

    with pytest.raises(SupplierError) as info:
        execute_choice(supplier.client, body(), "x7")

    assert not isinstance(info.value, HoldConflict)
    assert supplier.paths == ["/seat-holds/12/confirm"]


@pytest.mark.parametrize("failure", [409, 404, 500, httpx2.ConnectError("down")])
def test_a_failed_release_does_not_stop_the_others(failure):
    supplier = Supplier(fail={"/seat-holds/13/release": failure})

    result = execute_choice(supplier.client, body(confirm=12, release=(13, 14)), "x7")

    assert supplier.paths == ["/seat-holds/12/confirm", "/seat-holds/13/release", "/seat-holds/14/release"]
    assert result == SagaResult(confirmed=12, released=(14,), failed_releases=1)


def test_every_release_failing_is_counted():
    supplier = Supplier(fail={"/seat-holds/13/release": 500, "/seat-holds/14/release": 500})

    result = execute_choice(supplier.client, body(confirm=None, release=(13, 14)), "x7")

    assert result == SagaResult(confirmed=None, released=(), failed_releases=2)


def test_a_hold_of_another_case_is_a_failure_after_the_call():
    supplier = Supplier(case_id="99")

    with pytest.raises(SupplierError):
        execute_choice(supplier.client, body(), "x7")

    result = execute_choice(supplier.client, body(confirm=None), "x7")
    assert result.failed_releases == 1  # the release answered a hold of another case


def test_no_url_key_or_body_in_any_log_line(caplog):
    supplier = Supplier(fail={"/seat-holds/12/confirm": 500})
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(SupplierError):
            execute_choice(supplier.client, body(), "x7")
        ok = Supplier(fail={"/seat-holds/13/release": 500})
        execute_choice(ok.client, body(), "x7")

    text = "\n".join(record.getMessage() for record in caplog.records)
    assert SECRET not in text
    assert "127.0.0.1" not in text
    assert "test-internal-key" not in text


def test_success_is_logged_with_ids_and_counts_only(caplog):
    supplier = Supplier()
    with caplog.at_level(logging.INFO, logger="app.saga"):
        execute_choice(supplier.client, body(), "x7")

    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "case=7" in text and "confirmed=12" in text and "released=1" in text and "failed=0" in text


# ---- the body ----


@pytest.mark.parametrize(
    "data",
    [
        {"case_id": 7, "confirm_hold_id": None, "release_hold_ids": []},  # nothing to do
        {"case_id": 7, "confirm_hold_id": 12, "release_hold_ids": [13, 13]},  # duplicate
        {"case_id": 7, "confirm_hold_id": 12, "release_hold_ids": [12]},  # confirm id inside release list
        {"case_id": 7, "confirm_hold_id": None, "release_hold_ids": [1, 2, 3]},  # 3 release ids
        {"case_id": 7, "confirm_hold_id": 12.0, "release_hold_ids": []},  # float id
        {"case_id": 7.0, "confirm_hold_id": 12, "release_hold_ids": []},
        {"case_id": 7, "confirm_hold_id": 12, "release_hold_ids": [13.0]},
        {"case_id": True, "confirm_hold_id": 12, "release_hold_ids": []},  # bool id
        {"case_id": 7, "confirm_hold_id": True, "release_hold_ids": []},
        {"case_id": 7, "confirm_hold_id": 12, "release_hold_ids": [True]},
        {"case_id": "7", "confirm_hold_id": 12, "release_hold_ids": []},  # text id
        {"case_id": 0, "confirm_hold_id": 12, "release_hold_ids": []},  # not positive
        {"case_id": 7, "confirm_hold_id": -1, "release_hold_ids": []},
        {"case_id": 7, "confirm_hold_id": 12, "release_hold_ids": [0]},
        {"case_id": 7, "confirm_hold_id": 12, "release_hold_ids": [], "extra": 1},  # extra field
        {"confirm_hold_id": 12, "release_hold_ids": []},  # missing case_id
        {"case_id": 7, "release_hold_ids": [1]},  # missing confirm_hold_id
        {"case_id": 7, "confirm_hold_id": 12},  # missing release_hold_ids
    ],
)
def test_bad_bodies_are_refused(data):
    with pytest.raises(ValidationError):
        ExecuteBody.model_validate(data)


@pytest.mark.parametrize(
    "data",
    [
        {"case_id": 7, "confirm_hold_id": 12, "release_hold_ids": []},
        {"case_id": 7, "confirm_hold_id": 12, "release_hold_ids": [13]},
        {"case_id": 7, "confirm_hold_id": None, "release_hold_ids": [13]},
        {"case_id": 7, "confirm_hold_id": None, "release_hold_ids": [13, 14]},
    ],
)
def test_good_bodies_are_accepted(data):
    assert ExecuteBody.model_validate(data).case_id == 7
