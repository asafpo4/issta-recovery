"""The INFO line of a successful run must reach CloudWatch. Lambda's Python runtime shows only warnings by default.

No network: urlopen is replaced. The test checks the record that the logger creates, which is what the runtime
would print. The key must never be in it.
"""

import json
import logging

import pytest

import handler

KEY = "test-webhook-key-0123456789"  # a test value, never a real key
TRIPS = "http://127.0.0.1:8000"


class Response:
    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def fake_urlopen(request, timeout=None):
    if request.full_url.startswith(handler.FEED_URL):
        answer = {"success": True, "result": {"records": []}}
        return Response(json.dumps(answer).encode())
    return Response(json.dumps({"rows": 0, "accepted": 0}).encode())


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.setenv("TRIPS_URL", TRIPS)
    monkeypatch.setenv("WEBHOOK_KEY", KEY)
    monkeypatch.setattr(handler.urllib.request, "urlopen", fake_urlopen)


def test_a_successful_run_records_one_info_line(caplog):
    # No caplog.at_level here: it would raise the root logger and hide a missing setLevel in handler.py.
    result = handler.lambda_handler({}, None)

    assert result["status"] == "ok"
    infos = [r for r in caplog.records if r.levelno == logging.INFO and r.name == "flight-watcher"]
    assert len(infos) == 1
    assert infos[0].getMessage().startswith("flight-watcher: ")


def test_the_info_line_holds_no_key(caplog):
    handler.lambda_handler({}, None)

    assert KEY not in caplog.text
