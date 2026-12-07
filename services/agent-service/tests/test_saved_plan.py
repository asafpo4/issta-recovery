"""PR 10.2: the allocation plan is saved in trips-service before the holds, and reused when the job comes again."""

import json
from datetime import timedelta

import httpx2
import pytest

from app.handler import make_handler
from app.llm import FakeLlm
from app.rules.amounts import load_amounts
from app.rules.distances import load_distances
from app.trips import TripsError
from test_handler import NOW, FakeSuppliers, FakeTrips, case, job, real_blocks, real_job


class CountingLlm(FakeLlm):
    def __init__(self):
        super().__init__()  # no script: the model is unavailable, so the fallback decides
        self.count = 0

    def complete(self, *args, **kwargs):
        self.count += 1
        return super().complete(*args, **kwargs)


def build(settings, suppliers, trips, llm=None, now=NOW):
    def client(fake):
        return httpx2.Client(base_url="http://127.0.0.1:9", transport=httpx2.MockTransport(fake))

    return make_handler(settings, client(suppliers), client(trips), load_distances(), load_amounts(),
                        lambda: now, llm or CountingLlm())


def offers_of(trips, case_id):
    return [body for cid, _, body in trips.requests if cid == case_id][-1]["offers"]  # the retry's post


def fail_the_first_run(settings, now=NOW):
    """The post of case 1 fails after every hold was made. Returns the fakes, ready for a retry."""
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips(status_by_case={1: 500})
    with pytest.raises(TripsError):
        build(settings, suppliers, trips)(real_job())
    trips.status_by_case = {}
    return suppliers, trips


def test_the_plan_is_saved_before_the_first_hold(settings):
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()
    saved_at_hold = []

    def watching(request):
        if request.url.path == "/seat-holds":
            saved_at_hold.append(bool(trips.plans))
        return suppliers(request)

    build(settings, watching, trips)(real_job())

    assert saved_at_hold and all(saved_at_hold)


def test_a_retry_reuses_the_plan_with_no_search_and_no_model_call(settings):
    suppliers, trips = fail_the_first_run(settings)
    first_holds = list(suppliers.holds.values())
    llm = CountingLlm()

    build(settings, suppliers, trips, llm)(real_job())

    assert suppliers.searches == 1  # only the first run searched
    assert llm.count == 0
    assert list(suppliers.holds.values()) == first_holds  # the same holds, no new one
    held_ids = sorted(o["hold_id"] for i in (1, 2) for o in offers_of(trips, i) if o["kind"] == "ALTERNATIVE")
    assert held_ids == [1, 2, 3, 4]
    assert trips.plan_calls == ["GET", "PUT", "GET"]


@pytest.mark.parametrize("gone", ["stored", "timed out"])
def test_a_case_that_is_no_longer_open_gets_no_hold_and_no_post(settings, gone):
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()
    if gone == "stored":
        trips.stored[1] = {}
    else:
        trips.not_open.add(1)

    build(settings, suppliers, trips)(real_job())

    assert {call["case_id"] for call in suppliers.hold_calls} == {"2"}
    assert trips.ids() == [3, 2]  # case 3 is CONTACT in the job and behaves as before


def test_when_no_case_is_open_any_more_nothing_is_planned(settings):
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()
    trips.not_open.update({1, 2})
    llm = CountingLlm()

    build(settings, suppliers, trips, llm)(real_job())

    assert trips.ids() == [3]
    assert suppliers.searches == 0 and suppliers.hold_calls == [] and llm.count == 0


@pytest.mark.parametrize("method", ["GET", "PUT"])
def test_a_plan_call_that_fails_stops_the_job_before_any_hold(settings, method):
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()

    def broken(request):
        if "/plan" in request.url.path and request.method == method:
            return httpx2.Response(500, json={})
        return trips(request)

    with pytest.raises(TripsError):
        build(settings, suppliers, broken)(real_job())

    assert suppliers.hold_calls == []
    assert [i for i in trips.ids() if i != 3] == []


def test_a_saved_plan_that_cannot_be_read_stops_the_job_before_any_hold(settings):
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()
    trips.plans[3] = {"nonsense": 1}

    with pytest.raises(TripsError):
        build(settings, suppliers, trips)(real_job())

    assert suppliers.hold_calls == []


def test_a_released_hold_on_a_retry_moves_to_the_next_flight(settings):
    suppliers, trips = fail_the_first_run(settings)
    released = suppliers.hold_calls[0]  # case 1 on its first flight
    key = (released["case_id"], released["flight_number"], released["scheduled_time"])
    suppliers.holds[key] = {**suppliers.holds[key], "status": "RELEASED"}

    build(settings, suppliers, trips)(real_job())

    flights = [o["flight_number"] for o in offers_of(trips, 1) if o["kind"] == "ALTERNATIVE"]
    assert released["flight_number"] not in flights and len(flights) == 2


def test_a_very_late_retry_offers_no_hold_that_already_ended(settings):
    suppliers, trips = fail_the_first_run(settings)
    later = NOW + timedelta(hours=20)  # 2026-12-03 08:00: flight 563 (08:10) is too close

    build(settings, suppliers, trips, now=later)(real_job())

    for case_id in (1, 2):
        ends = [o["expires_at"] for o in offers_of(trips, case_id) if o["kind"] == "ALTERNATIVE"]
        assert all(end > "2026-12-03T08:00:00Z" for end in ends)
