"""The trips-service client: the body it sends, the headers, and what it does with each answer."""

import json
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx2
import pytest

from app.trips import (
    CONNECT_TIMEOUT_S,
    READ_TIMEOUT_S,
    AlternativePayload,
    RefundPayload,
    TripsAnswer,
    TripsError,
    get_trips_client,
    post_offers,
)

UTC = timezone.utc
KEY = "test-internal-key-0123456789"
SECRET_BODY = "SECRET-BODY-TEXT"


def alternative(**changes):
    data = dict(flight_number="569", direction="D", airport_code="ATH",
                scheduled_time=datetime(2026, 12, 3, 15, 45, tzinfo=UTC), hold_id=1,
                compensation_amount=Decimal("0"), expires_at=datetime(2026, 12, 3, 12, 0, tzinfo=UTC))
    return AlternativePayload(**{**data, **changes})


def refund(**changes):
    data = dict(refund_amount=Decimal("1840"), compensation_amount=Decimal("0"))
    return RefundPayload(**{**data, **changes})


def client_with(handler):
    return httpx2.Client(base_url="http://127.0.0.1:8000", transport=httpx2.MockTransport(handler))


def reply(status=201, body=None):
    body = {"status": "stored", "case_status": "OFFERED"} if body is None else body
    return lambda request: httpx2.Response(status, json=body)


def post(client, offers=(), case_id=7, request_id="d3-c7"):
    return post_offers(client, KEY, case_id, list(offers), request_id)


def test_the_request_has_the_path_the_headers_and_the_body():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(201, json={"status": "stored", "case_status": "OFFERED"})

    post(client_with(handler), [alternative(), refund()])

    request = seen[0]
    assert request.method == "POST"
    assert request.url.path == "/internal/cases/7/offers"
    assert request.headers["X-Internal-Key"] == KEY
    assert request.headers["X-Request-ID"] == "d3-c7"
    assert json.loads(request.content) == {"offers": [
        {"kind": "ALTERNATIVE", "flight_number": "569", "direction": "D", "airport_code": "ATH",
         "scheduled_time": "2026-12-03T15:45:00Z", "hold_id": 1, "compensation_amount": "0.00",
         "expires_at": "2026-12-03T12:00:00Z"},
        {"kind": "REFUND", "refund_amount": "1840.00", "compensation_amount": "0.00"},
    ]}


def test_money_goes_as_text_with_two_decimals():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx2.Response(201, json={"status": "stored", "case_status": "CONTACT"})

    post(client_with(handler), [refund(refund_amount=Decimal("460.5"), compensation_amount=Decimal("1530"))])

    assert seen[0]["offers"][0]["refund_amount"] == "460.50"
    assert seen[0]["offers"][0]["compensation_amount"] == "1530.00"


def test_an_empty_list_is_posted_as_an_empty_list():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx2.Response(201, json={"status": "stored", "case_status": "CONTACT"})

    post(client_with(handler), [])

    assert seen == [{"offers": []}]


@pytest.mark.parametrize("bad", [datetime(2026, 12, 3, 15, 45), datetime(2026, 12, 3, 17, 45, tzinfo=timezone(timedelta(hours=2)))])
def test_a_time_that_is_not_utc_is_refused_when_the_offer_is_built(bad):
    with pytest.raises(ValueError):
        alternative(scheduled_time=bad)


@pytest.mark.parametrize("status, body, expected", [
    (201, {"status": "stored", "case_status": "OFFERED"}, TripsAnswer(status="stored", case_status="OFFERED")),
    (200, {"status": "duplicate"}, TripsAnswer(status="duplicate", case_status=None)),
])
def test_201_and_200_are_answers(status, body, expected):
    assert post(client_with(reply(status, body))) == expected


@pytest.mark.parametrize("status", [204, 301, 302, 401, 404, 409, 422, 500, 502, 503])
def test_any_other_status_raises_with_only_the_status(status):
    with pytest.raises(TripsError) as exc:
        post(client_with(reply(status, {"detail": SECRET_BODY})))

    assert str(status) in str(exc.value)
    assert SECRET_BODY not in str(exc.value)


@pytest.mark.parametrize("error", [httpx2.ConnectError, httpx2.ReadTimeout, httpx2.ConnectTimeout])
def test_a_connection_error_or_a_timeout_raises_with_only_the_class_name(error):
    def handler(request):
        raise error(f"x http://127.0.0.1:8000/internal/cases/7/offers {KEY}")

    with pytest.raises(TripsError) as exc:
        post(client_with(handler))

    text = str(exc.value)
    assert error.__name__ in text
    assert "127.0.0.1" not in text and "internal" not in text and KEY not in text
    assert exc.value.__cause__ is None


@pytest.mark.parametrize("content", [
    b"not json", b"[]", b'{"status": "stored"}'.replace(b"stored", b"weird"),
    json.dumps({"status": "stored", "case_status": "OFFERED", "token": SECRET_BODY}).encode(),
])
def test_a_bad_answer_body_raises_without_the_body(content):
    with pytest.raises(TripsError) as exc:
        post(client_with(lambda request: httpx2.Response(201, content=content)))

    assert SECRET_BODY not in str(exc.value)


def test_errors_and_logs_have_no_key_no_url_and_no_body(caplog):
    caplog.set_level(logging.DEBUG)

    with pytest.raises(TripsError) as exc:
        post(client_with(reply(500, {"detail": SECRET_BODY})))

    assert KEY not in str(exc.value) and KEY not in caplog.text
    assert "127.0.0.1" not in caplog.text and "/internal" not in caplog.text
    assert SECRET_BODY not in caplog.text


@pytest.mark.parametrize("name", ["httpx2", "httpcore"])
def test_the_http_library_does_not_log_requests_at_info_level(name):
    assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING


def test_the_client_has_the_base_url_short_timeouts_and_no_redirects(settings):
    client = get_trips_client(settings)

    assert str(client.base_url).rstrip("/") == "http://127.0.0.1:8000"
    assert client.timeout.connect == CONNECT_TIMEOUT_S == 2
    assert client.timeout.read == READ_TIMEOUT_S == 5
    assert client.follow_redirects is False


# ---------------------------------------------------------------- the explanation (PR 7.7)
def test_the_explanation_key_is_in_the_body_only_when_there_is_one():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx2.Response(201, json={"status": "stored", "case_status": "OFFERED"})

    post_offers(client_with(handler), KEY, 7, [refund()], "d3-c7")
    post_offers(client_with(handler), KEY, 7, [refund()], "d3-c7", None)
    post_offers(client_with(handler), KEY, 7, [refund()], "d3-c7", "About your rights\nText.")

    assert "explanation" not in seen[0] and "explanation" not in seen[1]
    assert seen[2]["explanation"] == "About your rights\nText." and seen[2]["offers"] == seen[0]["offers"]
