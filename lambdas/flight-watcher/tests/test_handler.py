"""Tests for handler.py, the flight watcher. No network: urlopen is replaced in every test."""

import json
import urllib.error
import urllib.parse

import pytest

import handler
from handler import WatcherError

KEY = "test-webhook-key-0123456789"  # a test value, never a real key
TRIPS = "http://127.0.0.1:8000"
FIVE_FIELDS = {"CHFLTN", "CHAORD", "CHSTOL", "CHPTOL", "CHRMINE"}
COUNTS = {
    "rows": 1,
    "skipped": 0,
    "flights": 1,
    "accepted": 1,
    "duplicate": 0,
    "ignored": 0,
    "conflicts": 0,
    "delayed_2h": 0,
}


def raw(number="6H 890", direction="D", status="ON TIME", country="HUNGARY", scheduled="2026-12-08T10:00:00"):
    """One record as data.gov.il returns it, with the extra fields the watcher must not send."""
    return {
        "_id": 9,
        "CHOPER": "6H",
        "CHFLTN": number,
        "CHAORD": direction,
        "CHLOC1": "BUD",
        "CHLOCCT": country,
        "CHSTOL": scheduled,
        "CHPTOL": scheduled,
        "CHRMINE": status,
    }


def feed_answer(records) -> bytes:
    return json.dumps({"success": True, "result": {"records": records}}).encode()


class Response:
    """What urlopen returns: a body to read, used as a context manager."""

    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Network:
    """Replaces urlopen. Records every request; `feed` and `trips` answer for the test (or raise)."""

    def __init__(self):
        self.requests = []
        self.timeouts = []
        self.feed = lambda request: Response(feed_answer([raw()]))
        self.trips = lambda request: Response(json.dumps(COUNTS).encode())

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        self.timeouts.append(timeout)
        if request.full_url.startswith(handler.FEED_URL):
            return self.feed(request)
        return self.trips(request)

    def feed_requests(self):
        return [r for r in self.requests if r.full_url.startswith(handler.FEED_URL)]

    def trips_requests(self):
        return [r for r in self.requests if not r.full_url.startswith(handler.FEED_URL)]


@pytest.fixture
def net(monkeypatch):
    network = Network()
    monkeypatch.setattr(handler.urllib.request, "urlopen", network)
    return network


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.setenv("TRIPS_URL", TRIPS)
    monkeypatch.setenv("WEBHOOK_KEY", KEY)


def posted_rows(net) -> list[dict]:
    (request,) = net.trips_requests()
    return json.loads(request.data)["rows"]


def fail_with(exc):
    def raise_it(request):
        raise exc

    return raise_it


# --- the feed request ---


def test_the_feed_is_asked_for_the_airline_with_a_generic_user_agent(net):
    handler.run(TRIPS, KEY)

    (request,) = net.feed_requests()
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)
    assert query["resource_id"] == [handler.RESOURCE_ID]
    assert json.loads(query["filters"][0]) == {"CHOPER": "6H"}
    assert query["limit"] == [str(handler.MAX_ROWS + 1)]
    assert request.get_header("User-agent") == handler.USER_AGENT
    assert "issta" not in handler.USER_AGENT.lower()
    assert net.timeouts[0] == handler.FEED_TIMEOUT_S


def test_a_feed_answer_without_records_is_an_error_and_nothing_is_sent(net):
    net.feed = lambda request: Response(json.dumps({"success": False}).encode())

    with pytest.raises(WatcherError):
        handler.run(TRIPS, KEY)
    assert net.trips_requests() == []


@pytest.mark.parametrize(
    "exc",
    [
        urllib.error.HTTPError("https://data.gov.il", 500, "Server Error", None, None),
        urllib.error.URLError("no route"),
        TimeoutError("too slow"),
    ],
)
def test_a_feed_that_is_down_is_one_error_and_nothing_is_sent(net, exc):
    net.feed = fail_with(exc)

    with pytest.raises(WatcherError) as error:
        handler.run(TRIPS, KEY)

    assert net.trips_requests() == []
    assert "\n" not in str(error.value)


@pytest.mark.parametrize("answer", [[], [1, 2], "text", {"success": True, "result": []}, {"success": True, "result": "x"}])
def test_an_answer_of_the_wrong_shape_is_an_error_not_a_crash(net, answer):
    net.feed = lambda request: Response(json.dumps(answer).encode())

    with pytest.raises(WatcherError):
        handler.run(TRIPS, KEY)
    assert net.trips_requests() == []


def test_a_feed_that_is_not_json_is_an_error(net):
    net.feed = lambda request: Response(b"<html>maintenance</html>")

    with pytest.raises(WatcherError):
        handler.run(TRIPS, KEY)


# --- domestic rows and the five fields ---


def test_domestic_rows_are_dropped_whatever_the_spelling(net):
    net.feed = lambda request: Response(
        feed_answer([raw(number="6H 890"), raw(number="6H 100", country="ISRAEL"), raw(number="6H 101", country=" israel ")])
    )

    handler.run(TRIPS, KEY)

    assert [row["CHFLTN"] for row in posted_rows(net)] == ["6H 890"]


def test_a_row_without_a_country_is_not_dropped(net):
    record = raw()
    del record["CHLOCCT"]
    net.feed = lambda request: Response(feed_answer([record]))

    handler.run(TRIPS, KEY)

    assert len(posted_rows(net)) == 1


def test_only_the_five_fields_are_posted(net):
    handler.run(TRIPS, KEY)

    (row,) = posted_rows(net)
    assert set(row) == FIVE_FIELDS
    assert row["CHRMINE"] == "ON TIME"


# --- the 1000-row limit: stop, never cut ---


def test_a_feed_of_exactly_1000_rows_is_posted(net):
    net.feed = lambda request: Response(feed_answer([raw()] * handler.MAX_ROWS))

    handler.run(TRIPS, KEY)

    assert len(posted_rows(net)) == handler.MAX_ROWS


def test_more_than_1000_rows_stops_with_an_error_and_sends_nothing(net):
    net.feed = lambda request: Response(feed_answer([raw()] * (handler.MAX_ROWS + 1)))

    with pytest.raises(WatcherError, match="1000"):
        handler.run(TRIPS, KEY)
    assert net.trips_requests() == []


# --- trips-service ---


def test_the_rows_go_to_the_flight_status_endpoint_with_the_key_in_a_header(net):
    handler.run(TRIPS, KEY)

    (request,) = net.trips_requests()
    assert request.full_url == TRIPS + "/webhooks/flight-status"
    assert request.get_method() == "POST"
    assert request.get_header("X-webhook-key") == KEY
    assert request.get_header("Content-type") == "application/json"
    assert request.get_header("User-agent") == handler.USER_AGENT


def test_a_trailing_slash_in_the_address_is_not_doubled(net):
    handler.run(TRIPS + "/", KEY)

    assert net.trips_requests()[0].full_url == TRIPS + "/webhooks/flight-status"


def test_trips_down_is_one_clear_error_without_the_key(net):
    net.trips = fail_with(urllib.error.URLError(ConnectionRefusedError("refused")))

    with pytest.raises(WatcherError) as error:
        handler.run(TRIPS, KEY)

    assert str(error.value) == "trips-service is not reachable"
    assert KEY not in str(error.value)


@pytest.mark.parametrize("status", [401, 422, 502])
def test_an_error_answer_from_trips_is_an_error_without_its_body(net, status):
    net.trips = fail_with(urllib.error.HTTPError(TRIPS, status, "error", None, None))

    with pytest.raises(WatcherError) as error:
        handler.run(TRIPS, KEY)

    assert str(status) in str(error.value)


def test_an_answer_that_is_not_our_shape_is_an_error(net):
    net.trips = lambda request: Response(b'{"unexpected": true}')

    with pytest.raises(WatcherError):
        handler.run(TRIPS, KEY)


def test_a_full_run_returns_the_counts_of_trips(net):
    assert handler.run(TRIPS, KEY) == COUNTS


# --- the Lambda handler: returns normally, never raises ---


def test_the_lambda_returns_ok_with_the_counts(net):
    assert handler.lambda_handler({}, None) == {"status": "ok", **COUNTS}


def test_the_lambda_returns_normally_when_trips_is_down_and_logs_one_line(net, caplog):
    net.trips = fail_with(urllib.error.URLError("refused"))

    result = handler.lambda_handler({}, None)

    assert result["status"] == "error"
    errors = [record for record in caplog.records if record.levelname == "ERROR"]
    assert len(errors) == 1
    assert KEY not in caplog.text


def test_the_lambda_returns_normally_when_the_feed_is_down(net):
    net.feed = fail_with(urllib.error.URLError("no route"))

    assert handler.lambda_handler({}, None)["status"] == "error"


def test_the_lambda_without_settings_sends_nothing(net, monkeypatch):
    monkeypatch.delenv("TRIPS_URL")

    assert handler.lambda_handler({}, None)["status"] == "error"
    assert net.requests == []


def test_the_lambda_ignores_a_from_file_in_the_event(net):
    # --from-file exists only on the command line: an event cannot make the watcher read a file.
    handler.lambda_handler({"from_file": "/etc/hostname"}, None)

    assert len(net.feed_requests()) == 1


def test_a_missing_key_names_only_the_variable(net, monkeypatch):
    monkeypatch.delenv("WEBHOOK_KEY")

    with pytest.raises(WatcherError) as error:
        handler.get_config()

    assert str(error.value) == "WEBHOOK_KEY is not set"


# --- the command line ---


def test_main_prints_the_counts_and_exits_0_without_the_key(net, capsys):
    assert handler.main([]) == 0

    out = capsys.readouterr().out
    assert "accepted=1" in out
    assert KEY not in out


def test_main_exits_1_with_one_line_on_error_and_no_key(net, capsys):
    net.trips = fail_with(urllib.error.URLError("refused"))

    assert handler.main([]) == 1

    captured = capsys.readouterr()
    assert captured.err.strip() == "flight-watcher stopped: trips-service is not reachable"
    assert KEY not in captured.out + captured.err


def test_from_file_replays_a_saved_answer_without_asking_the_feed(net, tmp_path, capsys):
    saved = tmp_path / "saved.json"
    saved.write_text(feed_answer([raw(status="CANCELED")]).decode())

    assert handler.main(["--from-file", str(saved)]) == 0

    assert net.feed_requests() == []
    assert posted_rows(net)[0]["CHRMINE"] == "CANCELED"


def test_from_file_that_is_not_a_saved_answer_exits_1(net, tmp_path, capsys):
    saved = tmp_path / "other.json"
    saved.write_text("{}")

    assert handler.main(["--from-file", str(saved)]) == 1

    assert "not a saved feed answer" in capsys.readouterr().err
    assert net.requests == []


def test_from_file_that_does_not_exist_exits_1(net, tmp_path, capsys):
    assert handler.main(["--from-file", str(tmp_path / "missing.json")]) == 1
    assert net.requests == []


def test_from_file_is_still_limited_to_1000_rows(net, tmp_path):
    saved = tmp_path / "big.json"
    saved.write_text(feed_answer([raw()] * (handler.MAX_ROWS + 1)).decode())

    assert handler.main(["--from-file", str(saved)]) == 1
    assert net.trips_requests() == []
