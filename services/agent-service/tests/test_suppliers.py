import json
import logging
from datetime import datetime, timedelta, timezone

import httpx2
import pytest
from moto import mock_aws  # noqa: F401  (the consumer test below uses the sqs fixture)

from app import queue
from app.candidates import fetch_nearby_blocks
from app.config import get_settings
from app.consumer import poll_once
from app.suppliers import READ_TIMEOUT_S, CONNECT_TIMEOUT_S, SeatBlock, SupplierError, get_suppliers_client, search_seat_blocks
from helpers import CANCELLED_TIME, block_json, cancelled_flight, job_body

UTC = timezone.utc
FROM = datetime(2026, 12, 8, 8, 0, tzinfo=UTC)
TO = datetime(2026, 12, 10, 8, 0, tzinfo=UTC)
SECRET_BODY = "SECRET-BODY-TEXT"


def client_with(handler):
    return httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(handler))


def answer(status=200, json_body=None, content=None):
    return lambda request: httpx2.Response(status, json=json_body) if content is None else httpx2.Response(status, content=content)


def search(client):
    return search_seat_blocks(client, "ATH", "D", FROM, TO)


def test_request_has_the_path_and_the_parameters_with_z():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(200, json=[])

    search(client_with(handler))

    request = seen[0]
    assert request.method == "GET"
    assert request.url.path == "/seat-blocks/search"
    assert dict(request.url.params) == {
        "airport_code": "ATH",
        "direction": "D",
        "from": "2026-12-08T08:00:00Z",
        "to": "2026-12-10T08:00:00Z",
    }


def test_good_answer_is_parsed():
    blocks = search(client_with(answer(json_body=[block_json(), block_json(flight_number="6H300", cancelled=True, free=0)])))

    assert [b.flight_number for b in blocks] == ["6H200", "6H300"]
    assert all(isinstance(b, SeatBlock) for b in blocks)
    assert blocks[0].scheduled_time == datetime(2026, 12, 8, 18, 0, tzinfo=UTC)
    assert blocks[1].cancelled is True


def test_empty_list_is_ok():
    assert search(client_with(answer(json_body=[]))) == []


@pytest.mark.parametrize("status", [500, 503, 404, 422, 302, 204, 401])
def test_a_status_that_is_not_200_raises(status):
    with pytest.raises(SupplierError) as exc:
        search(client_with(answer(status, json_body={"error": SECRET_BODY})))

    assert str(status) in str(exc.value)
    assert SECRET_BODY not in str(exc.value)


@pytest.mark.parametrize("error", [httpx2.ConnectError("boom http://127.0.0.1:8001/x"), httpx2.ReadTimeout("slow")])
def test_connection_errors_raise(error):
    def handler(request):
        raise error

    with pytest.raises(SupplierError) as exc:
        search(client_with(handler))

    assert type(error).__name__ in str(exc.value)
    assert "127.0.0.1" not in str(exc.value)
    assert exc.value.__cause__ is None  # the chained error can carry the URL


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        json.dumps({"blocks": []}),  # a dict, not a list
        json.dumps([block_json(free="many")]),
        json.dumps([{k: v for k, v in block_json().items() if k != "total"}]),  # a missing field
        json.dumps([block_json(scheduled_time="2026-12-08T18:00:00")]),  # a naive time
        json.dumps([block_json(scheduled_time="2026-12-08T20:00:00+02:00")]),  # not UTC
        json.dumps([block_json(extra=SECRET_BODY)]),  # an extra field
        json.dumps([block_json(direction="X")]),
        json.dumps(["text"]),
    ],
)
def test_a_bad_body_raises_without_the_body_in_the_message(content):
    with pytest.raises(SupplierError) as exc:
        search(client_with(answer(content=content)))

    assert "not valid" in str(exc.value)
    assert SECRET_BODY not in str(exc.value)


def test_error_text_has_no_url_and_no_body_in_the_log(caplog):
    caplog.set_level(logging.DEBUG)

    with pytest.raises(SupplierError):
        search(client_with(answer(500, json_body={"error": SECRET_BODY})))

    assert "127.0.0.1" not in caplog.text
    assert SECRET_BODY not in caplog.text


@pytest.mark.parametrize("name", ["httpx2", "httpcore"])
def test_the_http_library_does_not_log_requests_at_info_level(name):
    # The library would log "HTTP Request: GET <the full url>" at INFO.
    assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING


def test_client_has_the_base_url_and_short_timeouts():
    client = get_suppliers_client(get_settings())

    assert str(client.base_url).startswith("http://127.0.0.1:8001")
    assert (CONNECT_TIMEOUT_S, READ_TIMEOUT_S) == (2, 5)
    assert client.timeout.connect == 2 and client.timeout.read == 5
    assert client.follow_redirects is False


# fetch_nearby_blocks: one fetch per flight, for the window
def test_fetch_nearby_blocks_asks_for_the_window():
    seen = []

    def handler(request):
        seen.append(dict(request.url.params))
        return httpx2.Response(200, json=[block_json()])

    now = CANCELLED_TIME - timedelta(hours=10)
    blocks = fetch_nearby_blocks(client_with(handler), cancelled_flight(), now)

    assert len(blocks) == 1
    assert seen == [{
        "airport_code": "ATH",
        "direction": "D",
        "from": "2026-12-08T06:00:00Z",  # now + 4h, later than 48h before the flight
        "to": "2026-12-10T12:00:00Z",
    }]


def test_fetch_nearby_blocks_does_not_call_when_nothing_can_fit():
    def handler(request):
        raise AssertionError("suppliers-sim must not be called")

    now = CANCELLED_TIME + timedelta(hours=48)

    assert fetch_nearby_blocks(client_with(handler), cancelled_flight(), now) == []


# A down suppliers-sim: the job fails and the message stays on the queue.
def test_a_down_suppliers_sim_keeps_the_message_and_logs_no_url(sqs, settings, caplog):
    caplog.set_level(logging.INFO)
    sqs.send_message(QueueUrl=queue.queue_url(sqs, settings), MessageBody=job_body())

    def down(request):
        raise httpx2.ConnectError("refused http://127.0.0.1:8001/seat-blocks/search")

    def handler(job):
        fetch_nearby_blocks(client_with(down), cancelled_flight(), CANCELLED_TIME - timedelta(hours=10))

    poll_once(sqs, settings, handler, wait_seconds=0, visibility_timeout=0)

    again = queue.receive_jobs(sqs, settings, wait_seconds=0, visibility_timeout=60)
    assert len(again) == 1 and again[0].receive_count == 2
    assert "SupplierError" in caplog.text
    assert "127.0.0.1" not in caplog.text
    assert "seat-blocks" not in caplog.text
