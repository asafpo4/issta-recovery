"""The client call that holds seats (hold_seats), with a mock transport: no network."""

import json
import logging
from datetime import datetime, timedelta, timezone

import httpx2
import pytest

from app.suppliers import Hold, SupplierError, hold_seats
from helpers import hold_json, seat_block

UTC = timezone.utc
EXPIRES = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
SECRET_BODY = "SECRET-BODY-TEXT"
CASE_ID = "case-secret-77"
BLOCK = seat_block()  # 6H200, D, 2026-12-08 18:00Z


def client_with(handler):
    return httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(handler))


def answer(status=201, json_body=None, content=None):
    return lambda request: httpx2.Response(status, json=json_body) if content is None else httpx2.Response(status, content=content)


def hold(client, case_id=CASE_ID, passengers=2, expires_at=EXPIRES):
    return hold_seats(client, case_id, BLOCK, passengers, expires_at)


def test_request_has_the_path_and_the_exact_json_body():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(201, json=hold_json())

    hold(client_with(handler), case_id="42", passengers=2)

    request = seen[0]
    assert request.method == "POST"
    assert request.url.path == "/seat-holds"
    assert json.loads(request.content) == {
        "case_id": "42",
        "flight_number": "6H200",
        "direction": "D",
        "scheduled_time": "2026-12-08T18:00:00Z",
        "passengers": 2,
        "expires_at": "2026-12-08T15:00:00Z",
    }


@pytest.mark.parametrize("status", [201, 200])
def test_201_and_200_return_the_hold(status):
    result = hold(client_with(answer(status, json_body=hold_json())))

    assert isinstance(result, Hold)
    assert result.id == 7
    assert result.status == "HELD"
    assert result.expires_at == EXPIRES


def test_409_returns_none_and_the_body_is_not_read():
    # A body that is not even JSON: if the client read it, the call would fail.
    assert hold(client_with(answer(409, content="not json"))) is None


@pytest.mark.parametrize("status", [404, 422, 500, 503, 302, 204, 401])
def test_any_other_status_raises(status):
    with pytest.raises(SupplierError) as exc:
        hold(client_with(answer(status, json_body={"error": SECRET_BODY})))

    assert str(status) in str(exc.value)
    assert SECRET_BODY not in str(exc.value)


@pytest.mark.parametrize("error", [httpx2.ConnectError("boom http://127.0.0.1:8001/x"), httpx2.ReadTimeout("slow")])
def test_connection_errors_and_timeouts_raise(error):
    def handler(request):
        raise error

    with pytest.raises(SupplierError) as exc:
        hold(client_with(handler))

    assert type(error).__name__ in str(exc.value)
    assert "127.0.0.1" not in str(exc.value)
    assert exc.value.__cause__ is None  # the chained error can carry the URL


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        json.dumps([hold_json()]),  # a list, not an object
        json.dumps(hold_json(id="seven")),
        json.dumps({k: v for k, v in hold_json().items() if k != "expires_at"}),  # a missing field
        json.dumps(hold_json(expires_at="2026-12-08T15:00:00")),  # a naive time
        json.dumps(hold_json(expires_at="2026-12-08T17:00:00+02:00")),  # not UTC
        json.dumps(hold_json(extra=SECRET_BODY)),  # an extra field
        json.dumps(hold_json(direction="X")),
    ],
)
@pytest.mark.parametrize("status", [201, 200])
def test_a_bad_body_raises_without_the_body_in_the_message(content, status):
    with pytest.raises(SupplierError) as exc:
        hold(client_with(answer(status, content=content)))

    assert "not valid" in str(exc.value)
    assert SECRET_BODY not in str(exc.value)


@pytest.mark.parametrize("status_text", ["CONFIRMED", "weird"])
@pytest.mark.parametrize("status", [201, 200])
def test_a_hold_that_is_not_held_raises(status, status_text):
    # Using such a hold would give a traveler an offer with no seats behind it.
    with pytest.raises(SupplierError) as exc:
        hold(client_with(answer(status, json_body=hold_json(status=status_text))))

    assert "not HELD" in str(exc.value)
    assert status_text not in str(exc.value)


def test_a_naive_or_non_utc_expiry_is_refused_before_any_call():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx2.Response(201, json=hold_json())

    client = client_with(handler)
    for bad in (datetime(2026, 12, 8, 15, 0), datetime(2026, 12, 8, 17, 0, tzinfo=timezone(timedelta(hours=2)))):
        with pytest.raises(ValueError):
            hold(client, expires_at=bad)

    assert calls == []


@pytest.mark.parametrize("status", [201, 200, 409, 500, 404])
def test_no_url_no_case_id_and_no_body_in_the_log_or_the_error(caplog, status):
    caplog.set_level(logging.DEBUG)
    error_text = ""

    try:
        hold(client_with(answer(status, json_body={"error": SECRET_BODY})))
    except SupplierError as exc:
        error_text = str(exc)

    for secret in ("127.0.0.1", "8001", "/seat-holds", SECRET_BODY, CASE_ID):
        assert secret not in caplog.text
        assert secret not in error_text


# ---- confirm_hold and release_hold (5.3) ----

from app.suppliers import HoldConflict, confirm_hold, release_hold  # noqa: E402


def finish_client(handler):
    return client_with(handler)


@pytest.mark.parametrize("function, path, status", [(confirm_hold, "/seat-holds/7/confirm", "CONFIRMED"), (release_hold, "/seat-holds/7/release", "RELEASED")])
def test_finish_calls_the_right_path_with_the_request_id_and_returns_the_hold(function, path, status):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(200, json=hold_json(status=status))

    result = function(finish_client(handler), 7, "42", "x42")

    assert isinstance(result, Hold)
    assert result.status == status
    assert seen[0].method == "POST"
    assert seen[0].url.path == path
    assert seen[0].headers["X-Request-ID"] == "x42"
    assert seen[0].content == b""


@pytest.mark.parametrize("function", [confirm_hold, release_hold])
def test_finish_409_raises_hold_conflict_and_never_reads_the_body(function):
    client = finish_client(answer(409, content=SECRET_BODY))

    with pytest.raises(HoldConflict) as info:
        function(client, 7, "42", "x42")

    assert isinstance(info.value, SupplierError)
    assert SECRET_BODY not in str(info.value)
    assert "409" in str(info.value)


@pytest.mark.parametrize("function", [confirm_hold, release_hold])
@pytest.mark.parametrize("status", [404, 422, 500, 503, 302])
def test_finish_other_statuses_raise_a_plain_supplier_error(function, status):
    with pytest.raises(SupplierError) as info:
        function(finish_client(answer(status, content=SECRET_BODY)), 7, "42", "x42")

    assert not isinstance(info.value, HoldConflict)
    assert str(status) in str(info.value)
    assert SECRET_BODY not in str(info.value)


@pytest.mark.parametrize("function, wrong", [(confirm_hold, "RELEASED"), (confirm_hold, "HELD"), (release_hold, "CONFIRMED"), (release_hold, "HELD")])
def test_finish_answer_with_the_wrong_status_raises(function, wrong):
    with pytest.raises(SupplierError) as info:
        function(finish_client(answer(200, json_body=hold_json(status=wrong))), 7, "42", "x42")

    assert wrong not in str(info.value)


@pytest.mark.parametrize("function, status", [(confirm_hold, "CONFIRMED"), (release_hold, "RELEASED")])
def test_finish_answer_for_another_case_or_hold_raises(function, status):
    other_case = answer(200, json_body=hold_json(status=status, case_id="99"))
    other_hold = answer(200, json_body=hold_json(status=status, id=8))

    for handler in (other_case, other_hold):
        with pytest.raises(SupplierError) as info:
            function(finish_client(handler), 7, "42", "x42")
        assert "99" not in str(info.value)


@pytest.mark.parametrize("function", [confirm_hold, release_hold])
def test_finish_bad_body_and_connection_errors_raise_without_details(function):
    with pytest.raises(SupplierError) as bad:
        function(finish_client(answer(200, content=SECRET_BODY)), 7, "42", "x42")
    with pytest.raises(SupplierError) as extra:
        function(finish_client(answer(200, json_body={**hold_json(status="CONFIRMED"), "extra": SECRET_BODY})), 7, "42", "x42")

    def refuse(request):
        raise httpx2.ConnectError("boom " + str(request.url))

    with pytest.raises(SupplierError) as down:
        function(finish_client(refuse), 7, "42", "x42")

    for info in (bad, extra, down):
        assert SECRET_BODY not in str(info.value)
        assert "127.0.0.1" not in str(info.value)
    assert "ConnectError" in str(down.value)


@pytest.mark.parametrize("status", [201, 200])
def test_a_released_hold_counts_as_a_conflict(status):
    # The same case and flight again gets the old RELEASED hold, which holds no seats: take another flight.
    assert hold(client_with(answer(status, json_body=hold_json(status="RELEASED")))) is None
