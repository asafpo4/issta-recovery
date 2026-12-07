"""A delay of 8h or more: the flight itself, at its new time, is offered to every case. Fakes of test_handler.py."""

import json
from datetime import timedelta

import httpx2
import pytest

from app.config import get_settings
from app.handler import make_handler
from app.jobs import Job
from app.priority import case_facts
from app.rules.amounts import load_amounts
from app.rules.cancellation import cancellation_amounts
from app.rules.distances import load_distances
from helpers import block_json, make_job
from test_handler import FLIGHT_TIME, NOW, FakeSuppliers, FakeTrips, case, real_blocks, z

NEW_TIME = FLIGHT_TIME + timedelta(hours=9)  # 2026-12-04T01:20Z
ONLY_563 = [b for b in real_blocks() if b["flight_number"] == "563"]  # not exempt, half compensation


def late_block(new_time=NEW_TIME, **changes):
    values = {"flight_number": "565", "scheduled_time": z(new_time), "total": 5, "sold": 0, "free": 5}
    return block_json(**(values | changes))


class Suppliers(FakeSuppliers):
    """FakeSuppliers plus the single-block read, where the private block of the delayed flight is found."""

    def __init__(self, blocks, late, **kwargs):
        super().__init__(blocks, **kwargs)
        self.late, self.reads = late, 0
        if late:
            self.free[(late["flight_number"], late["scheduled_time"])] = late["free"]

    def __call__(self, request):
        if request.method == "GET" and request.url.path == "/seat-blocks":
            self.reads += 1
            if self.late is None:
                return httpx2.Response(404, json={"detail": "x"})
            return httpx2.Response(200, json=self.late)
        return super().__call__(request)


def late_job(new_time=NEW_TIME, cases=None, notice=None, **changes) -> Job:
    flight_time = new_time - timedelta(hours=9)
    body = make_job(
        flight={"flight_number": "565", "direction": "D", "airport_code": "ATH", "scheduled_time": z(flight_time)},
        notice_at=z(notice or flight_time - timedelta(days=3)),
        new_time=z(new_time),
        cases=cases or [case(1, 2)],
        **changes,
    )
    return Job.model_validate_json(json.dumps(body))


def handler_for(suppliers, trips):
    return make_handler(
        get_settings(),
        httpx2.Client(base_url="http://127.0.0.1:9", transport=httpx2.MockTransport(suppliers)),
        httpx2.Client(base_url="http://127.0.0.1:9", transport=httpx2.MockTransport(trips)),
        load_distances(), load_amounts(), lambda: NOW,
    )


def run(blocks=ONLY_563, late="default", job=None):
    job = job or late_job()
    suppliers = Suppliers(blocks, late_block(job.new_time) if late == "default" else late)
    trips = FakeTrips()
    handler_for(suppliers, trips)(job)
    return suppliers, trips


def offers(trips, case_id=1):
    return trips.body(case_id)["offers"]


def delayed(trips, case_id=1, new_time=NEW_TIME):
    return [o for o in offers(trips, case_id) if o.get("scheduled_time") == z(new_time)]


def test_it_is_option_2_after_the_other_flight_with_the_refunds_compensation_never_half():
    _, trips = run()

    other, own, refund = offers(trips)
    assert (other["flight_number"], other["compensation_amount"]) == ("563", "1530.00")
    assert other["half_compensation"] is True
    assert (own["flight_number"], own["scheduled_time"]) == ("565", z(NEW_TIME))
    assert own["compensation_amount"] == refund["compensation_amount"] == "3060.00"
    assert not own.get("half_compensation")


def test_an_exempt_other_flight_makes_both_compensations_zero():
    _, trips = run(blocks=real_blocks())

    kinds = offers(trips)
    assert len(kinds) == 3
    assert (delayed(trips)[0]["compensation_amount"], kinds[-1]["compensation_amount"]) == ("0.00", "0.00")


def test_with_no_other_flight_it_is_option_1():
    _, trips = run(blocks=[])

    own, refund = offers(trips)
    assert (own["scheduled_time"], refund["kind"]) == (z(NEW_TIME), "REFUND")
    assert own["compensation_amount"] == "3060.00"


@pytest.mark.parametrize(
    "new_time",
    [NOW + timedelta(hours=2), NOW + timedelta(hours=72)],
    ids=["under 4h away", "over 48h later"],
)
def test_it_is_offered_close_to_now_and_far_from_the_ticket_time(new_time):
    job = late_job(new_time=new_time)
    if new_time > NOW + timedelta(hours=48):  # the ticket time is more than 48h before the new one
        job = job.model_copy(update={"flight": job.flight.model_copy(update={"scheduled_time": NOW + timedelta(hours=4)})})

    _, trips = run(blocks=[], job=job)

    assert len(delayed(trips, new_time=new_time)) == 1


@pytest.mark.parametrize(
    "new_in, expires_in",
    [(timedelta(hours=40), timedelta(hours=24)), (timedelta(hours=3), timedelta(hours=2))],
)
def test_its_hold_ends_after_24h_or_1h_before_it(new_in, expires_in):
    _, trips = run(blocks=[], job=late_job(new_time=NOW + new_in))

    assert delayed(trips, new_time=NOW + new_in)[0]["expires_at"] == z(NOW + expires_in)


def test_the_other_flight_keeps_todays_expiry():
    _, trips = run()

    assert offers(trips)[0]["expires_at"] == "2026-12-03T05:10:00Z"  # 3h before 563, as without a delay


@pytest.mark.parametrize(
    "new_in, late",
    [
        (timedelta(hours=1), "default"),  # 1h exactly is not more than 1h
        (timedelta(hours=30), None),  # no block
        (timedelta(hours=30), "cancelled"),
        (timedelta(hours=30), "full"),
    ],
)
def test_when_it_cannot_be_offered_the_job_is_a_plain_cancellation(new_in, late):
    job = late_job(new_time=NOW + new_in)
    if late == "cancelled":
        late = late_block(job.new_time, cancelled=True, free=0)
    elif late == "full":
        late = late_block(job.new_time, free=0)
    plain = job.model_copy(update={"new_time": None})

    _, trips = run(late=late, job=job)
    _, expected = run(late=None, job=plain)

    assert trips.body(1) == expected.body(1)


def test_a_plain_cancellation_never_reads_a_single_block():
    suppliers, _ = run(late=None, job=late_job().model_copy(update={"new_time": None}))

    assert suppliers.reads == 0


def test_a_block_that_also_shows_in_the_search_is_offered_once():
    _, trips = run(blocks=[late_block()])

    assert len(delayed(trips)) == 1 and len(offers(trips)) == 2


def test_a_retry_with_the_saved_plan_offers_and_holds_it_once():
    suppliers = Suppliers(ONLY_563, late_block())
    trips = FakeTrips(status_by_case={1: 500})
    handler = handler_for(suppliers, trips)
    with pytest.raises(Exception):
        handler(late_job())
    held = len(suppliers.holds)
    trips.status_by_case, trips.requests = {}, []

    handler(late_job())

    assert len(suppliers.holds) == held == 2
    assert len(delayed(trips)) == 1
    assert delayed(trips)[0]["expires_at"] == z(NOW + timedelta(hours=24))


def stay(check_in, check_out, nightly="2200.00"):
    return {"check_in": check_in, "check_out": check_out, "nightly_price": nightly, "free_cancel_until": "2025-12-01"}


def test_with_no_hotel_night_left_it_is_offered_with_the_stay_cancelled():
    one_night = case(1, 2) | {"hotel": stay("2026-12-03", "2026-12-04", "600.00")}

    _, trips = run(blocks=[], job=late_job(cases=[one_night]))

    hotel = delayed(trips)[0]["hotel"]
    assert (hotel["cancelled"], hotel["nights_lost"], hotel["returned"]) == (True, 1, "600.00")


def test_the_hotel_cap_does_not_apply_to_it():
    returning = case(1, 2, leg="return") | {"hotel": stay("2026-11-28", "2026-12-03", "5000.00")}

    _, trips = run(blocks=[], job=late_job(cases=[returning]))

    assert delayed(trips)[0]["hotel"]["extra_nights"] >= 1


def test_case_facts_use_the_delayed_hotel_outcome_only_when_it_is_offered():
    job = late_job(cases=[case(1, 2) | {"hotel": stay("2026-12-03", "2026-12-06", "600.00")}])
    amounts = cancellation_amounts(2, 1, job.notice_at, job.flight.scheduled_time, load_amounts())

    offered = case_facts(job, job.cases[0], amounts, delayed=True)
    not_offered = case_facts(job, job.cases[0], amounts)

    assert offered.no_flight_hotel_cost == 600  # one night lost: the arrival moves to 12-04
    assert not_offered.no_flight_hotel_cost == 600  # the refund cancels the stay: one night penalty
    same_night = late_job(new_time=NOW + timedelta(hours=26), cases=[case(1, 2) | {"hotel": stay("2026-12-03", "2026-12-06", "600.00")}])
    assert case_facts(same_night, same_night.cases[0], amounts, delayed=True).no_flight_hotel_cost == 0
    assert case_facts(same_night, same_night.cases[0], amounts).no_flight_hotel_cost == 600
