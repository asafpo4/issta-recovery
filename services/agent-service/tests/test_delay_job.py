"""PR 9.4: a DELAY_5H job. Candidates, allocation and holds as for a cancellation; no compensation, no explanation.

suppliers-sim and trips-service are the fakes of test_handler.py.
"""

import json
from datetime import datetime, timedelta, timezone

import httpx2
import pytest

from app.config import get_settings
from app.handler import make_handler
from app.holding import hold_expiry
from app.jobs import Job, JobParseError, parse_job
from app.llm import LlmError
from app.rules.amounts import load_amounts
from app.rules.delay import delay_amounts
from app.rules.distances import load_distances
from helpers import job_body, make_job
from test_handler import FLIGHT_TIME, NOW, FakeSuppliers, FakeTrips, real_blocks, z

UTC = timezone.utc
NEW_TIME = FLIGHT_TIME + timedelta(hours=6)  # 2026-12-03 22:20 UTC


def delay_job(new_time=NEW_TIME, leg="outbound", cases=None) -> dict:
    case = {"case_id": 1, "status": "OPEN", "booking_id": 10, "passenger_count": 2,
            "package_price": "500.00", "leg": leg}
    return make_job(
        type="DELAY_5H",
        new_time=z(new_time),
        notice_at=z(NOW),
        flight={"flight_number": "565", "direction": "D", "airport_code": "ATH", "scheduled_time": z(FLIGHT_TIME)},
        cases=cases or [case],
    )


def run(job: dict, now=NOW):
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()
    prompts = []

    class Llm:
        def complete(self, prompt, *args, **kwargs):
            prompts.append(prompt)
            raise LlmError("unavailable")

    handler = make_handler(
        get_settings(),
        httpx2.Client(base_url="http://127.0.0.1:9", transport=httpx2.MockTransport(suppliers)),
        httpx2.Client(base_url="http://127.0.0.1:9", transport=httpx2.MockTransport(trips)),
        load_distances(), load_amounts(), lambda: now, llm=Llm(),
    )
    handler(Job.model_validate_json(json.dumps(job)))
    return suppliers, trips, prompts


def posted(trips) -> dict:
    ((case_id, _, body),) = trips.requests
    return body


# --- the job format ---


def test_a_delay_job_parses_with_its_new_time():
    job = parse_job(json.dumps(delay_job()))

    assert (job.type, job.new_time) == ("DELAY_5H", NEW_TIME)


def test_a_delay_job_without_a_new_time_is_refused():
    body = delay_job()
    del body["new_time"]

    with pytest.raises(JobParseError):
        parse_job(json.dumps(body))


def test_a_cancellation_job_may_carry_a_new_time():
    job = parse_job(job_body(new_time="2026-12-04T19:00:00Z"))  # a delay of 8h or more

    assert (job.type, job.new_time) == ("CANCELLED", datetime(2026, 12, 4, 19, 0, tzinfo=UTC))


def test_the_new_time_of_a_cancellation_does_not_end_the_holds_early():
    job = delay_job(new_time=NOW + timedelta(hours=9)) | {"type": "CANCELLED"}

    suppliers, _, _ = run(job)

    assert suppliers.hold_calls
    assert z(NOW + timedelta(hours=8)) not in {c["expires_at"] for c in suppliers.hold_calls}


def test_a_new_time_that_is_not_utc_is_refused():
    with pytest.raises(JobParseError):
        parse_job(json.dumps(delay_job() | {"new_time": "2026-12-04T00:20:00+02:00"}))


# --- the rules ---


@pytest.mark.parametrize("tier", [1, 2, 3])
@pytest.mark.parametrize("passengers", [1, 4])
def test_no_compensation_and_the_refund_of_the_table(tier, passengers):
    table = load_amounts()

    amounts = delay_amounts(passengers, tier, FLIGHT_TIME, table)

    assert amounts.compensation_amount == 0
    assert amounts.alternative_window is None  # no alternative can owe compensation
    assert amounts.refund_amount == table.get(2026, tier).refund * passengers


@pytest.mark.parametrize(
    "departure_in, new_time_in, expected_in",
    [
        (timedelta(hours=40), timedelta(hours=40), timedelta(hours=24)),  # 24h is the earliest
        (timedelta(hours=10), timedelta(hours=40), timedelta(hours=7)),  # 3h before the alternative
        (timedelta(hours=40), timedelta(hours=6), timedelta(hours=5)),  # 1h before the delayed flight
    ],
)
def test_a_hold_ends_at_the_earliest_of_the_three(departure_in, new_time_in, expected_in):
    assert hold_expiry(NOW, NOW + departure_in, NOW + new_time_in) == NOW + expected_in


# --- the job ---


@pytest.mark.parametrize("leg, refund", [("outbound", "1.00"), ("return", "0.50")])
def test_the_offers_owe_no_compensation_and_the_refund_follows_the_leg(leg, refund):
    _, trips, _ = run(delay_job(leg=leg))

    offers = posted(trips)["offers"]
    full = load_amounts().get(2026, 1).refund * 2
    assert [o["kind"] for o in offers] == ["ALTERNATIVE", "ALTERNATIVE", "REFUND"]
    assert {o["compensation_amount"] for o in offers} == {"0.00"}
    assert float(offers[-1]["refund_amount"]) == float(full) * float(refund)


def test_one_allocation_call_and_no_explanation():
    _, trips, prompts = run(delay_job())

    assert all("re-book airline passengers" in p for p in prompts)  # only the allocation prompt
    assert len(prompts) <= 2  # the allocation, with its one retry
    assert "explanation" not in posted(trips) or posted(trips)["explanation"] is None


def test_the_holds_end_one_hour_before_the_new_time():
    suppliers, _, _ = run(delay_job(new_time=NOW + timedelta(hours=8)))

    assert suppliers.hold_calls
    assert {c["expires_at"] for c in suppliers.hold_calls} == {z(NOW + timedelta(hours=7))}


@pytest.mark.parametrize("new_time", [NOW, NOW - timedelta(minutes=1)])
def test_a_new_time_that_passed_gives_an_empty_list(new_time):
    suppliers, trips, prompts = run(delay_job(new_time=new_time))

    assert posted(trips)["offers"] == []
    assert (suppliers.searches, suppliers.hold_calls, prompts) == (0, [], [])


@pytest.mark.parametrize("left", [timedelta(minutes=30), timedelta(hours=1)])
def test_when_no_hold_can_be_valid_only_the_refund_is_posted(left):
    suppliers, trips, _ = run(delay_job(new_time=NOW + left))

    assert [o["kind"] for o in posted(trips)["offers"]] == ["REFUND"]  # trips-service makes the case CONTACT
    assert suppliers.hold_calls == []
