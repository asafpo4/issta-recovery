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


@pytest.mark.parametrize("status_text", ["RELEASED", "CONFIRMED", "weird"])
@pytest.mark.parametrize("status", [201, 200])
def test_a_hold_that_is_not_held_raises(status, status_text):
    # If a hold was released and the same case and flight ask again, suppliers-sim returns the old
    # RELEASED hold with 200 and does NOT hold the seats again. Using it would give a traveler an offer
    # with no seats behind it.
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
