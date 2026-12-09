"""The smoke guard (18.5): a job whose flight number starts with SMK uses no real model, searches no real seats and
makes no hold. Every other job behaves as before. Both services are fakes (httpx2.MockTransport); no network."""

import json
from datetime import timedelta

import httpx2
import pytest

from app.handler import is_smoke_flight, make_handler, smoke_suppliers_client
from app.jobs import Job
from app.llm import LlmError
from app.rules.amounts import load_amounts
from app.rules.distances import load_distances
from helpers import make_job
from test_handler import FLIGHT_TIME, NOW, FakeSuppliers, FakeTrips, build, case, real_blocks, z


class CountingLlm:
    """A model client that counts its calls and always fails: a job that uses it falls back, and the count shows it."""

    def __init__(self):
        self.calls = 0

    def complete(self, prompt: str) -> str:
        self.calls += 1
        raise LlmError("other", "counting")


def job_of(flight_number: str, cases=None) -> Job:
    cases = cases or [case(1, 2), case(2, 1, leg="return")]
    return Job.model_validate(make_job(
        disruption_id=3,
        flight={"flight_number": flight_number, "direction": "D", "airport_code": "ATH", "scheduled_time": z(FLIGHT_TIME)},
        notice_at=z(FLIGHT_TIME - timedelta(days=3)),
        cases=cases,
    ))


def run(settings, flight_number, llm=None):
    """One job through a handler whose fake suppliers HAS real candidate flights near the cancelled one."""
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()
    suppliers_client = httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(suppliers))
    trips_client = httpx2.Client(base_url="http://127.0.0.1:8000", transport=httpx2.MockTransport(trips))
    handle = make_handler(settings, suppliers_client, trips_client, load_distances(), load_amounts(),
                          lambda: NOW, llm)
    handle(job_of(flight_number))
    return suppliers, trips


# ---------------------------------------------------------------- the one place of the check
@pytest.mark.parametrize(
    ("flight_number", "smoke"),
    [
        ("SMK001", True), ("SMK", True), ("SMK-A", True),
        ("smk001", False), ("Smk001", False), ("SMk001", False),  # case-exact
        ("6HSMK1", False), ("565SMK", False), ("XSMK001", False), ("S MK001", False), (" SMK001", False), ("", False),
        ("565", False), ("6H123", False),
    ],
)
def test_only_a_flight_number_that_STARTS_with_SMK_in_capitals_is_a_smoke_flight(flight_number, smoke):
    assert is_smoke_flight(flight_number) is smoke


# ---------------------------------------------------------------- the smoke job
def test_a_smoke_job_makes_no_model_call_and_the_real_client_is_not_used(settings):
    llm = CountingLlm()
    run(settings, "SMK001", llm)
    assert llm.calls == 0  # an LlmError would have been hidden by the fallback: the count is what shows it


def test_a_smoke_job_searches_no_seats_and_holds_none_though_real_flights_are_near(settings):
    suppliers, trips = run(settings, "SMK001", CountingLlm())
    assert suppliers.searches == 0 and suppliers.hold_calls == []  # the real suppliers client is never asked
    assert sorted(trips.ids()) == [1, 2]


def test_a_smoke_job_gets_the_refund_only_and_the_fixed_template(settings):
    _, trips = run(settings, "SMK001", CountingLlm())
    for case_id in (1, 2):
        body = trips.body(case_id)
        assert [offer["kind"] for offer in body["offers"]] == ["REFUND"]  # no candidate, so no alternative
        assert body["explanation"].startswith("About your rights\n")
        assert "replacement flight" not in body["explanation"]  # the template of "no replacement flights"


def test_a_smoke_job_is_not_stopped_by_the_default_model_client_either(settings):
    # llm=None builds the client of LLM_MODE (fake in the tests); the smoke job must not need it.
    suppliers, trips = run(settings, "SMK001")
    assert suppliers.searches == 0 and sorted(trips.ids()) == [1, 2]


def test_the_log_of_a_smoke_job_has_no_flight_number(settings, caplog):
    caplog.set_level("DEBUG")
    run(settings, "SMK001", CountingLlm())
    assert "SMK001" not in caplog.text and "smoke" in caplog.text.lower()


# ---------------------------------------------------------------- every other job is unchanged
def test_a_normal_job_still_uses_the_model_the_search_and_the_holds(settings):
    llm = CountingLlm()
    suppliers, trips = run(settings, "565", llm)
    assert llm.calls >= 1
    assert suppliers.searches == 1 and len(suppliers.hold_calls) == 4
    assert sorted(trips.ids()) == [1, 2]


def test_a_normal_job_gives_the_same_offers_as_a_handler_without_the_guard(settings):
    # The same job, once with a model that fails (so the allocation falls back) and once with the default client:
    # the guard changes nothing for a normal flight.
    _, with_spy = run(settings, "565", CountingLlm())
    _, default = run(settings, "565")
    assert with_spy.stored == default.stored


@pytest.mark.parametrize("flight_number", ["6HSMK1", "565SMK", "XSMK001", "smk001", "Smk001"])
def test_a_flight_number_that_only_contains_smk_or_has_other_capitals_is_not_a_smoke_job(settings, flight_number):
    llm = CountingLlm()
    suppliers, _ = run(settings, flight_number, llm)
    assert llm.calls >= 1 and suppliers.searches == 1


# ---------------------------------------------------------------- the seat client of a smoke job
def test_the_smoke_seat_client_has_no_seats_and_never_leaves_the_process():
    client = smoke_suppliers_client()
    search = client.get("/seat-blocks/search", params={"airport_code": "ATH", "direction": "D",
                                                       "from": "2026-12-01T00:00:00Z", "to": "2026-12-09T00:00:00Z"})
    assert search.status_code == 200 and search.json() == []
    assert client.get("/seat-blocks", params={"flight_number": "565"}).status_code == 404
    assert client.post("/seat-holds", json={"case_id": "1"}).status_code == 404  # a hold is never made
    assert client.base_url.host.endswith(".invalid")  # no real host: a request could not even be routed


def test_the_smoke_seat_client_is_used_for_a_smoke_job_and_makes_no_request_to_the_real_one(settings):
    suppliers, _ = run(settings, "SMK001", CountingLlm())
    assert suppliers.searches == 0
    body = json.dumps([r for r in suppliers.hold_calls])
    assert body == "[]"


# ---------------------------------------------------------------- the smoke graph is built once, and only when needed
def test_the_smoke_graph_is_not_built_for_normal_jobs_and_built_once_for_smoke_jobs(settings, monkeypatch):
    from app import handler as handler_module

    calls = []
    real = handler_module.build_graph
    monkeypatch.setattr(handler_module, "build_graph", lambda deps: calls.append(deps) or real(deps))
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()
    suppliers_client = httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(suppliers))
    trips_client = httpx2.Client(base_url="http://127.0.0.1:8000", transport=httpx2.MockTransport(trips))
    handle = make_handler(settings, suppliers_client, trips_client, load_distances(), load_amounts(), lambda: NOW,
                          CountingLlm())

    handle(job_of("565"))
    assert len(calls) == 1  # a service that sees only normal jobs compiles one graph, as before
    handle(job_of("SMK001"))
    handle(job_of("SMK002"))
    assert len(calls) == 2  # the smoke graph, once, for both smoke jobs
    assert calls[1].retriever is None and calls[1].suppliers_client is not suppliers_client
    assert calls[1].trips_client is trips_client  # the offers still go to the real trips-service
