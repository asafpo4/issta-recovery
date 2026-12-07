"""The job handler (4.8b): a job goes in, the offers of every case go to trips-service.

Both services are faked with httpx2.MockTransport: FakeSuppliers (seat blocks and holds, like suppliers-sim)
and FakeTrips (stores the first body of a case, answers 200 duplicate for a repeat, like trips-service).
"""

import json
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx2
import pytest

from app import queue
from app.consumer import poll_once
from app.handler import make_handler
from app.jobs import Job
from app.rules.amounts import AmountsTable, TierAmounts, load_amounts
from app.rules.distances import load_distances
from app.suppliers import SupplierError
from app.trips import TripsError
from helpers import block_json, job_body, make_job

UTC = timezone.utc
KEY = "test-internal-key-0123456789"
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
FLIGHT_TIME = datetime(2026, 12, 3, 16, 20, tzinfo=UTC)  # cancelled 565 D, ATH (1,194 km: tier 1)
SECRET_BODY = "SECRET-BODY-TEXT"


def z(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


# The same four flights as the 4.6 and 4.7 tests: 14 free seats on each.
def real_blocks(free=14):
    return [
        block_json(flight_number="563", scheduled_time="2026-12-03T08:10:00Z", free=free, sold=6),
        block_json(flight_number="569", scheduled_time="2026-12-03T15:45:00Z", free=free, sold=6),
        block_json(flight_number="561", scheduled_time="2026-12-04T07:00:00Z", free=free, sold=6),
        block_json(flight_number="565", scheduled_time="2026-12-04T13:25:00Z", free=free, sold=6),
    ]


class FakeSuppliers:
    def __init__(self, blocks, search_status=200, hold_status=None):
        self.blocks = blocks
        self.search_status, self.hold_status = search_status, hold_status
        self.searches, self.hold_calls = 0, []
        self.holds = {}  # (case_id, flight_number, scheduled_time) -> hold json
        self.free = {(b["flight_number"], b["scheduled_time"]): b["free"] for b in blocks}

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET" and request.url.path == "/seat-blocks/search":
            self.searches += 1
            if self.search_status != 200:
                return httpx2.Response(self.search_status, json={"detail": SECRET_BODY})
            lo, hi = request.url.params["from"], request.url.params["to"]
            wanted = [b for b in self.blocks if lo <= b["scheduled_time"] <= hi]
            return httpx2.Response(200, json=wanted)
        if request.method == "GET" and request.url.path == "/seat-blocks":  # one block: this fake has none
            return httpx2.Response(404, json={"detail": SECRET_BODY})
        assert request.method == "POST" and request.url.path == "/seat-holds"
        body = json.loads(request.content)
        self.hold_calls.append(body)
        if self.hold_status is not None:
            return httpx2.Response(self.hold_status, json={"detail": SECRET_BODY})
        key = (body["case_id"], body["flight_number"], body["scheduled_time"])
        if key in self.holds:
            return httpx2.Response(200, json=self.holds[key])
        seat_key = (body["flight_number"], body["scheduled_time"])
        if self.free[seat_key] < body["passengers"]:
            return httpx2.Response(409, json={"detail": SECRET_BODY})
        self.free[seat_key] -= body["passengers"]
        hold = {"id": len(self.holds) + 1, **{k: body[k] for k in
                ("case_id", "flight_number", "direction", "scheduled_time", "passengers", "expires_at")},
                "status": "HELD", "created_at": z(NOW)}
        self.holds[key] = hold
        return httpx2.Response(201, json=hold)


class FakeTrips:
    def __init__(self, status_by_case=None, error=None):
        self.status_by_case = status_by_case or {}
        self.error = error
        self.requests = []  # (case_id, headers, body) of the offer posts only
        self.stored = {}
        self.plans = {}  # disruption id -> the saved plan
        self.plan_calls = []  # "GET" or "PUT"
        self.not_open = set()  # case ids that left OPEN without a post (10 minute rule, a choice)

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if self.error:
            raise self.error(f"x {request.url} {request.headers['X-Internal-Key']}")
        if request.url.path.startswith("/internal/disruptions/"):
            return self.plan(request, int(request.url.path.split("/")[3]))
        case_id = int(request.url.path.split("/")[3])
        body = json.loads(request.content)
        self.requests.append((case_id, request.headers, body))
        if case_id in self.status_by_case:
            return httpx2.Response(self.status_by_case[case_id], json={"detail": SECRET_BODY})
        if case_id in self.stored:
            return httpx2.Response(200, json={"status": "duplicate"})
        self.stored[case_id] = body
        return httpx2.Response(201, json={"status": "stored", "case_status": "OFFERED"})

    def plan(self, request, disruption_id):
        self.plan_calls.append(request.method)
        if request.method == "PUT":
            self.plans.setdefault(disruption_id, json.loads(request.content)["plan"])  # the first write wins
            return httpx2.Response(200, json={"plan": self.plans[disruption_id]})
        open_ids = [i for i in range(1, 100) if i not in self.stored and i not in self.not_open]
        return httpx2.Response(200, json={"plan": self.plans.get(disruption_id), "open_case_ids": open_ids})

    def ids(self):
        return [case_id for case_id, _, _ in self.requests]

    def body(self, case_id):
        return next(body for cid, _, body in self.requests if cid == case_id)


def case(case_id, passengers, leg="outbound", status="OPEN"):
    return {"case_id": case_id, "status": status, "booking_id": case_id * 10, "passenger_count": passengers,
            "package_price": "500.00", "leg": leg}


def job(cases, airport="ATH", notice_days=3, disruption_id=3):
    return Job.model_validate(make_job(
        disruption_id=disruption_id,
        flight={"flight_number": "565", "direction": "D", "airport_code": airport, "scheduled_time": z(FLIGHT_TIME)},
        notice_at=z(FLIGHT_TIME - timedelta(days=notice_days)),
        cases=cases,
    ))


def build(settings, suppliers, trips, amounts=None):
    suppliers_client = httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(suppliers))
    trips_client = httpx2.Client(base_url="http://127.0.0.1:8000", transport=httpx2.MockTransport(trips))
    return make_handler(settings, suppliers_client, trips_client, load_distances(), amounts or load_amounts(),
                        lambda: NOW)


def alt(flight, hold_id, compensation, expires, when, half=False):
    body = {"kind": "ALTERNATIVE", "flight_number": flight, "direction": "D", "airport_code": "ATH",
            "scheduled_time": when, "hold_id": hold_id, "compensation_amount": compensation, "expires_at": expires}
    if half:  # section 6(b): the key is sent only for a halved alternative
        body["half_compensation"] = True
    return body


def without_explanation(body):
    """The body of a post, without its explanation. Since PR 7.7 every post that has offers also has the rights text
    (the fixed template while there is no retriever); these tests are about the offers, so the text is checked here
    only for its heading and then left out. The texts themselves are tested in test_job_graph_explain.py."""
    assert body["explanation"].startswith("About your rights\n")
    return {key: value for key, value in body.items() if key != "explanation"}


def refund(amount, compensation):
    return {"kind": "REFUND", "refund_amount": amount, "compensation_amount": compensation}


# ------------------------------------------------------------------ REAL NUMBERS: flight 565 on 2026-12-03
# Notice 3 days (band: under 7 days, window 1h earlier / 2h later), tier 1 (ATH 1,194 km): refund 920 and
# compensation 1,530 per passenger. Ranking: 569 (35 min earlier: exempt), 563 (same day), 561, 565.
# Case 1: 2 passengers, outbound. Case 2: 1 passenger, return. Case 3: CONTACT.
# Pass 1 holds: case 1 -> 569 (hold 1), case 2 -> 569 (hold 2). Pass 2: case 1 -> 563 (hold 3), case 2 -> 563 (hold 4).
# Expiry: 569 leaves 15:45, minus 3h is 12:45, but now + 24h is 12:00, so 12:00. 563 leaves 08:10, minus 3h = 05:10.
def real_job():
    return job([case(1, 2), case(2, 1, leg="return"), case(3, 1, status="CONTACT")])


def run_real(settings):
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()
    build(settings, suppliers, trips)(real_job())
    return suppliers, trips


def test_real_numbers_case_1_outbound_two_passengers(settings):
    _, trips = run_real(settings)

    assert without_explanation(trips.body(1)) == {"offers": [
        alt("569", 1, "0.00", "2026-12-03T12:00:00Z", "2026-12-03T15:45:00Z"),
        alt("563", 3, "1530.00", "2026-12-03T05:10:00Z", "2026-12-03T08:10:00Z", half=True),  # 8h10 earlier: half
        refund("1840.00", "0.00"),  # 920 x 2; compensation 0 because the held 569 is exempt (Q1)
    ]}


def test_real_numbers_case_2_return_one_passenger_gets_half_the_refund(settings):
    _, trips = run_real(settings)

    assert without_explanation(trips.body(2)) == {"offers": [
        alt("569", 2, "0.00", "2026-12-03T12:00:00Z", "2026-12-03T15:45:00Z"),
        alt("563", 4, "765.00", "2026-12-03T05:10:00Z", "2026-12-03T08:10:00Z", half=True),
        refund("460.00", "0.00"),  # 920 x 1 x 1/2
    ]}


def test_real_numbers_a_contact_case_gets_an_empty_list_and_goes_first(settings):
    suppliers, trips = run_real(settings)

    assert trips.body(3) == {"offers": []}
    assert trips.ids() == [3, 1, 2]  # CONTACT first (no planning), then the OPEN cases in case id order
    assert all(call["case_id"] != "3" for call in suppliers.hold_calls)


def test_real_numbers_one_search_and_four_holds_with_the_case_id_as_text(settings):
    suppliers, _ = run_real(settings)

    assert suppliers.searches == 1
    assert [(c["case_id"], c["flight_number"], c["passengers"]) for c in suppliers.hold_calls] == [
        ("1", "569", 2), ("2", "569", 1), ("1", "563", 2), ("2", "563", 1)]


def test_every_post_has_the_key_and_the_request_id(settings):
    _, trips = run_real(settings)

    for case_id, headers, _ in trips.requests:
        assert headers["X-Internal-Key"] == KEY
        assert headers["X-Request-ID"] == f"d3-c{case_id}"


def test_the_job_is_not_changed(settings):
    the_job = real_job()
    before = the_job.model_dump()
    build(settings, FakeSuppliers(real_blocks()), FakeTrips())(the_job)

    assert the_job.model_dump() == before


# ------------------------------------------------------------------ refund and compensation
def test_a_case_with_no_option_gets_the_refund_only(settings):
    suppliers, trips = FakeSuppliers(real_blocks(free=0)), FakeTrips()

    build(settings, suppliers, trips)(job([case(1, 2)]))

    # No seat anywhere: 920 x 2 refund, and no alternative is held, so the full compensation 1,530 x 2.
    assert without_explanation(trips.body(1)) == {"offers": [refund("1840.00", "3060.00")]}
    assert suppliers.hold_calls == []


def test_notice_of_14_days_or_more_owes_no_compensation_when_nothing_is_offered(settings):
    trips = FakeTrips()

    build(settings, FakeSuppliers(real_blocks(free=0)), trips)(job([case(1, 2)], notice_days=20))

    assert without_explanation(trips.body(1)) == {"offers": [refund("1840.00", "0.00")]}


def test_a_return_leg_halves_the_refund_but_not_the_compensation(settings):
    only_563 = [b for b in real_blocks() if b["flight_number"] == "563"]  # not exempt: 8h10 earlier
    trips = FakeTrips()

    build(settings, FakeSuppliers(only_563), trips)(job([case(1, 1, leg="return")]))

    assert without_explanation(trips.body(1)) == {"offers": [
        alt("563", 1, "765.00", "2026-12-03T05:10:00Z", "2026-12-03T08:10:00Z", half=True),
        refund("460.00", "1530.00"),  # the refund keeps the full compensation (the band's amount), never halved
    ]}


def test_an_outbound_leg_gets_the_full_refund(settings):
    only_563 = [b for b in real_blocks() if b["flight_number"] == "563"]
    trips = FakeTrips()

    build(settings, FakeSuppliers(only_563), trips)(job([case(1, 1)]))

    assert trips.body(1)["offers"][-1] == refund("920.00", "1530.00")


def test_one_exempt_alternative_among_two_gives_refund_compensation_zero(settings):
    blocks = [b for b in real_blocks() if b["flight_number"] in ("569", "563")]
    trips = FakeTrips()

    build(settings, FakeSuppliers(blocks), trips)(job([case(1, 1)]))

    assert trips.body(1)["offers"][-1] == refund("920.00", "0.00")


def test_a_case_with_one_held_option_gets_one_alternative_and_the_refund(settings):
    only_569 = [b for b in real_blocks() if b["flight_number"] == "569"]
    trips = FakeTrips()

    build(settings, FakeSuppliers(only_569), trips)(job([case(1, 1)]))

    assert [o["kind"] for o in trips.body(1)["offers"]] == ["ALTERNATIVE", "REFUND"]


# ------------------------------------------------------------------ amounts that cannot be known
def test_an_unknown_airport_gives_every_case_an_empty_list_and_no_call_to_suppliers(settings, caplog):
    caplog.set_level(logging.INFO)
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()

    build(settings, suppliers, trips)(job([case(1, 2), case(2, 1), case(3, 1, status="CONTACT")], airport="XXX"))

    assert sorted(trips.ids()) == [1, 2, 3]
    assert all(body == {"offers": []} for _, _, body in trips.requests)
    assert suppliers.searches == 0 and suppliers.hold_calls == []
    assert "UnknownAirport" in caplog.text
    assert "XXX" not in caplog.text


def test_a_year_with_no_amounts_gives_every_open_case_an_empty_list(settings, caplog):
    caplog.set_level(logging.INFO)
    table_2025 = AmountsTable({(2025, 1): TierAmounts(refund=Decimal(900), compensation=Decimal(1500))})
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()

    build(settings, suppliers, trips, amounts=table_2025)(job([case(1, 2), case(2, 1)]))

    assert sorted(trips.ids()) == [1, 2]
    assert all(body == {"offers": []} for _, _, body in trips.requests)
    assert suppliers.searches == 0
    assert "AmountsNotFound" in caplog.text


def test_a_job_with_only_contact_cases_does_not_call_suppliers(settings):
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()

    build(settings, suppliers, trips)(job([case(1, 1, status="CONTACT")]))

    assert trips.body(1) == {"offers": []}
    assert suppliers.searches == 0


# ------------------------------------------------------------------ failures
@pytest.mark.parametrize("trips", [
    FakeTrips(status_by_case={1: 500}),
    FakeTrips(status_by_case={1: 401}),
    FakeTrips(error=httpx2.ReadTimeout),
    FakeTrips(error=httpx2.ConnectError),
])
def test_a_trips_failure_raises_trips_error(settings, trips):
    with pytest.raises(TripsError):
        build(settings, FakeSuppliers(real_blocks()), trips)(job([case(1, 1)]))


@pytest.mark.parametrize("suppliers", [
    FakeSuppliers(real_blocks(), search_status=503),
    FakeSuppliers(real_blocks(), hold_status=500),
])
def test_a_suppliers_failure_raises_supplier_error_and_posts_nothing(settings, suppliers):
    trips = FakeTrips()

    with pytest.raises(SupplierError):
        build(settings, suppliers, trips)(job([case(1, 1)]))

    assert trips.requests == []


def test_a_redelivery_posts_only_the_contact_case_again(settings):
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()
    handler = build(settings, suppliers, trips)

    handler(real_job())
    first = list(trips.requests)
    handler(real_job())  # the same job again: the queue delivered it twice

    second = trips.requests[len(first):]
    assert [(c, b) for c, _, b in second] == [(3, {"offers": []})]  # cases 1 and 2 are no longer OPEN
    assert len(suppliers.holds) == 4  # the same case and flight gives the same hold: nothing is held twice


def test_logs_and_errors_have_no_key_no_url_no_body_no_flight_number(settings, caplog):
    caplog.set_level(logging.DEBUG)
    handler = build(settings, FakeSuppliers(real_blocks()), FakeTrips(status_by_case={1: 500}))

    with pytest.raises(TripsError) as exc:
        handler(real_job())
    run_real(settings)

    seen = caplog.text + str(exc.value)
    for secret in (KEY, "127.0.0.1", "/internal", SECRET_BODY, "565"):
        assert secret not in seen
    assert "disruption 3" in caplog.text


# ------------------------------------------------------------------ end to end: queue -> consumer -> handler -> trips
def counts(sqs, settings):
    url = queue.queue_url(sqs, settings)
    attrs = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["All"])["Attributes"]
    return int(attrs["ApproximateNumberOfMessages"]), int(attrs["ApproximateNumberOfMessagesNotVisible"])


def end_to_end_body():
    return json.dumps(make_job(
        flight={"flight_number": "565", "direction": "D", "airport_code": "ATH", "scheduled_time": z(FLIGHT_TIME)},
        notice_at=z(FLIGHT_TIME - timedelta(days=3)),
        cases=[case(1, 2), case(2, 1, leg="return"), case(3, 1, status="CONTACT")],
    ))


def test_end_to_end_a_job_from_the_queue_reaches_trips_and_the_message_is_deleted(sqs, settings):
    sqs.send_message(QueueUrl=queue.queue_url(sqs, settings), MessageBody=end_to_end_body())
    trips = FakeTrips()
    handler = build(settings, FakeSuppliers(real_blocks()), trips)

    assert poll_once(sqs, settings, handler, wait_seconds=0, visibility_timeout=60) == 1

    assert trips.ids() == [3, 1, 2]
    assert trips.body(1)["offers"][-1] == refund("1840.00", "0.00")
    assert counts(sqs, settings) == (0, 0)


def test_end_to_end_a_trips_failure_keeps_the_message_and_a_redelivery_finishes_it(sqs, settings):
    sqs.send_message(QueueUrl=queue.queue_url(sqs, settings), MessageBody=end_to_end_body())
    trips = FakeTrips(status_by_case={2: 500})
    handler = build(settings, FakeSuppliers(real_blocks()), trips)

    poll_once(sqs, settings, handler, wait_seconds=0, visibility_timeout=0)  # case 2 fails: kept

    assert counts(sqs, settings) == (1, 0)
    trips.status_by_case.clear()  # trips-service is back
    poll_once(sqs, settings, handler, wait_seconds=0, visibility_timeout=0)
    assert counts(sqs, settings) == (0, 0)
    assert sorted(trips.stored) == [1, 2, 3]


def test_end_to_end_a_supplier_failure_keeps_the_message(sqs, settings):
    sqs.send_message(QueueUrl=queue.queue_url(sqs, settings), MessageBody=end_to_end_body())
    trips = FakeTrips()
    handler = build(settings, FakeSuppliers(real_blocks(), search_status=503), trips)

    poll_once(sqs, settings, handler, wait_seconds=0, visibility_timeout=0)

    again = queue.receive_jobs(sqs, settings, wait_seconds=0, visibility_timeout=60)
    assert len(again) == 1 and again[0].receive_count == 2
