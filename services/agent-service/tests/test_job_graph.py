"""The job graph (6.4): the handler's steps as a LangGraph graph, with the model in the allocation step.

The fakes (FakeSuppliers, FakeTrips, the real flight 565 numbers) are the ones of test_handler.py.
test_handler.py itself is NOT changed: it proves that with the fake model (unavailable) the offers are as before.
Here the model is a FakeLlm, so we can show: a good answer is used, every bad answer gives the same offers
as the fallback, and the failures leave the handler as before.
"""

import json
import logging

import httpx2
import pytest

from app import handler as handler_module
from app.handler import make_handler
from app.job_graph import JobGraphDeps, build_graph
from app.llm import FakeLlm, LlmError
from app.rules.amounts import load_amounts
from app.rules.distances import load_distances
from app.suppliers import SupplierError
from app.trips import TripsError
from test_handler import KEY, NOW, FakeSuppliers, FakeTrips, case, job, real_blocks, real_job

SECRET_MODEL_TEXT = "SECRET-MODEL-TEXT"

# Labels follow time: F1 = 563 (12-03 08:10), F2 = 569 (12-03 15:45), F3 = 561 (12-04 07:00), F4 = 565 (12-04 13:25).
# The fallback gives both cases [569, 563]. This answer is legal but different, and costs no more (both first
# choices are the exempt 569): case 1 gets 569 then 561, case 2 gets 569 (the code adds 563 as its second). Each of the four flights has 14 free seats, so every choice fits.
GOOD_ANSWER = '{"cases":[{"case_id":1,"options":["F2","F3"]},{"case_id":2,"options":["F2"]}]}'


def build(settings, suppliers, trips, llm):
    suppliers_client = httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(suppliers))
    trips_client = httpx2.Client(base_url="http://127.0.0.1:8000", transport=httpx2.MockTransport(trips))
    return make_handler(settings, suppliers_client, trips_client, load_distances(), load_amounts(),
                        lambda: NOW, llm=llm)


def run(settings, llm, the_job=None):
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()
    build(settings, suppliers, trips, llm)(the_job or real_job())
    return suppliers, trips


def posted(trips):
    return [(case_id, body) for case_id, _, body in trips.requests]


def flights_of(trips, case_id):
    return [o["flight_number"] for o in trips.body(case_id)["offers"] if o["kind"] == "ALTERNATIVE"]


def allocation_log_lines(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("allocation source=")]


# ------------------------------------------------------------------ the model is used when it passes the checks
def test_a_good_model_answer_decides_the_holds_and_the_offers(settings, caplog):
    caplog.set_level(logging.INFO)
    llm = FakeLlm(GOOD_ANSWER)

    suppliers, trips = run(settings, llm)

    assert flights_of(trips, 1) == ["569", "561"]  # the fallback would give 569 and 563
    assert flights_of(trips, 2) == ["569", "563"]
    # Holds: pass 1 = first choices (both on 569), pass 2 = second choices (case 1 on 561, case 2 on 563).
    assert [(h["case_id"], h["flight_number"]) for h in suppliers.hold_calls] == [
        ("1", "569"), ("2", "569"), ("1", "561"), ("2", "563")]
    assert len(llm.prompts) == 1  # one model call per job, not one per case
    assert allocation_log_lines(caplog) == ["allocation source=model reason=none"]


def test_the_refund_still_follows_the_alternatives_actually_held(settings):
    _, trips = run(settings, FakeLlm(GOOD_ANSWER))

    # Case 2 holds 569 (35 minutes earlier: exempt), so its refund has compensation 0.
    refund = [o for o in trips.body(2)["offers"] if o["kind"] == "REFUND"][0]
    assert refund["compensation_amount"] == "0.00"  # money is posted as text with 2 decimals


# ------------------------------------------------------------------ every bad model gives today's offers
def baseline(settings):
    suppliers, trips = run(settings, FakeLlm())  # no script: the model is unavailable
    return posted(trips), suppliers.hold_calls


@pytest.mark.parametrize("answer, reason", [
    (LlmError("timeout"), "llm_error:timeout"),
    (LlmError("access_denied"), "llm_error:access_denied"),
    (LlmError("bad_response"), "llm_error:bad_response"),
    (LlmError("other"), "llm_error:other"),
    (SECRET_MODEL_TEXT + " not json", "parse_error"),
    ('{"cases":[{"case_id":1,"options":["F1","F1"]},{"case_id":2,"options":["F2"]}]}', "check_failed"),
])
def test_a_bad_model_gives_the_same_offers_and_holds_as_the_fallback(settings, caplog, answer, reason):
    caplog.set_level(logging.INFO)
    expected_posts, expected_holds = baseline(settings)
    caplog.clear()

    suppliers, trips = run(settings, FakeLlm(answer))

    assert posted(trips) == expected_posts
    assert suppliers.hold_calls == expected_holds
    assert allocation_log_lines(caplog) == [f"allocation source=fallback reason={reason}"]


def test_a_value_error_in_the_facts_falls_back_and_never_calls_the_model(settings, caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    expected_posts, _ = baseline(settings)
    caplog.clear()

    def broken(ranked):
        raise ValueError("a flight is listed twice in one case")

    monkeypatch.setattr("app.job_graph.facts_from_ranked", broken)
    llm = FakeLlm(GOOD_ANSWER)

    _, trips = run(settings, llm)

    assert llm.prompts == []  # the model path failed before the model was asked
    assert posted(trips) == expected_posts
    assert allocation_log_lines(caplog) == ["allocation source=fallback reason=prompt_error"]


# ------------------------------------------------------------------ the branches (conditional edges)
def test_a_job_with_only_contact_cases_does_not_search_hold_or_ask_the_model(settings):
    llm = FakeLlm(GOOD_ANSWER)
    suppliers, trips = run(settings, llm, job([case(3, 1, status="CONTACT")]))

    assert trips.ids() == [3] and trips.body(3) == {"offers": []}
    assert suppliers.searches == 0 and suppliers.hold_calls == [] and llm.prompts == []


def test_an_unknown_airport_posts_empty_lists_and_does_not_search_hold_or_ask_the_model(settings):
    llm = FakeLlm(GOOD_ANSWER)
    suppliers, trips = run(settings, llm, job([case(1, 2), case(2, 1)], airport="ZZZ"))

    assert trips.ids() == [1, 2]
    assert trips.body(1) == {"offers": []} and trips.body(2) == {"offers": []}
    assert suppliers.searches == 0 and suppliers.hold_calls == [] and llm.prompts == []


def test_contact_cases_are_posted_first_then_open_cases_in_case_id_order(settings):
    _, trips = run(settings, FakeLlm(GOOD_ANSWER))

    assert trips.ids() == [3, 1, 2]


# ------------------------------------------------------------------ failures leave the handler as before
@pytest.mark.parametrize("suppliers", [
    FakeSuppliers(real_blocks(), search_status=503),
    FakeSuppliers(real_blocks(), hold_status=500),
])
def test_a_suppliers_failure_raises_supplier_error_and_posts_nothing(settings, suppliers):
    trips = FakeTrips()

    with pytest.raises(SupplierError):
        build(settings, suppliers, trips, FakeLlm(GOOD_ANSWER))(real_job())

    assert [c for c in trips.ids() if c != 3] == []  # only the CONTACT case (posted first) got through


def test_a_trips_failure_raises_trips_error_and_the_holds_stay_held(settings):
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips(status_by_case={1: 500})

    with pytest.raises(TripsError):
        build(settings, suppliers, trips, FakeLlm(GOOD_ANSWER))(real_job())

    # The holds were made before the post. Nothing is released (FakeSuppliers accepts only POST /seat-holds).
    assert len(suppliers.holds) == 4


def test_a_trips_failure_on_the_contact_post_raises_before_any_search(settings):
    suppliers = FakeSuppliers(real_blocks())

    with pytest.raises(TripsError):
        build(settings, suppliers, FakeTrips(status_by_case={3: 500}), FakeLlm(GOOD_ANSWER))(real_job())

    assert suppliers.searches == 0


def test_a_redelivery_posts_only_the_contact_case_again_with_the_model(settings):
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()
    handler = build(settings, suppliers, trips, FakeLlm(GOOD_ANSWER))

    handler(real_job())
    first = list(trips.requests)
    handler(real_job())

    assert [(c, b) for c, _, b in trips.requests[len(first):]] == [(3, {"offers": []})]
    assert len(suppliers.holds) == 4


# ------------------------------------------------------------------ logs
def test_the_logs_never_hold_the_prompt_the_answer_a_flight_number_or_a_key(settings, caplog):
    caplog.set_level(logging.DEBUG)

    run(settings, FakeLlm(SECRET_MODEL_TEXT + " not json"))
    run(settings, FakeLlm(GOOD_ANSWER))

    for text in (KEY, SECRET_MODEL_TEXT, "re-book airline passengers", "candidates", '"cases"', "565", "127.0.0.1"):
        assert text not in caplog.text
    # The allocation lines carry exactly the source and the reason.
    assert allocation_log_lines(caplog) == [
        "allocation source=fallback reason=parse_error",
        "allocation source=model reason=none",
    ]


# ------------------------------------------------------------------ the graph itself and how it is wired
def make_deps(llm):
    client = httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(FakeSuppliers([])))
    return JobGraphDeps(internal_key=KEY, suppliers_client=client, trips_client=client,
                        distances=load_distances(), amounts_table=load_amounts(), llm=llm)


def test_the_graph_has_the_planned_nodes_and_edges():
    drawing = build_graph(make_deps(FakeLlm())).get_graph()

    nodes = set(drawing.nodes) - {"__start__", "__end__"}
    edges = {(e.source, e.target, e.conditional) for e in drawing.edges}
    assert nodes == {"split_cases", "post_contact", "compute_amounts", "post_no_offers", "search_blocks",
                     "rank", "choose", "hold", "plan_explanations", "explain", "guardrail",
                     "finalize_explanations", "post_offers", "load_plan", "save_plan"}
    assert edges == {
        ("__start__", "split_cases", False),
        ("split_cases", "post_contact", False),
        ("post_contact", "__end__", True),  # no open cases
        ("post_contact", "load_plan", True),
        ("load_plan", "__end__", True),  # no case is still OPEN
        ("load_plan", "compute_amounts", True),
        ("compute_amounts", "hold", True),  # a saved plan
        ("compute_amounts", "search_blocks", True),  # amounts known
        ("compute_amounts", "post_no_offers", True),  # unknown airport or no amounts
        ("post_no_offers", "__end__", False),
        ("search_blocks", "rank", False),
        ("rank", "choose", False),
        ("choose", "save_plan", False),
        ("save_plan", "hold", False),
        ("hold", "plan_explanations", False),
        ("plan_explanations", "explain", True),  # there are passages for a situation
        ("plan_explanations", "finalize_explanations", True),  # no retriever, no passages: the template
        ("explain", "guardrail", False),
        ("guardrail", "explain", True),  # the retry back-edge
        ("guardrail", "finalize_explanations", True),
        ("finalize_explanations", "post_offers", False),
        ("post_offers", "__end__", False),
    }


def test_the_graph_is_built_once_per_handler_not_once_per_job(settings, monkeypatch):
    calls = []
    real = handler_module.build_graph
    monkeypatch.setattr(handler_module, "build_graph", lambda deps: calls.append(deps) or real(deps))
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()

    handler = build(settings, suppliers, trips, FakeLlm())
    handler(real_job())
    handler(real_job())

    assert len(calls) == 1


def test_a_given_llm_is_used_and_no_client_is_built(settings, monkeypatch):
    def not_allowed(_settings):
        raise AssertionError("get_llm_client must not be called when an llm is passed in")

    monkeypatch.setattr(handler_module, "get_llm_client", not_allowed)

    run(settings, FakeLlm(GOOD_ANSWER))  # would raise if the handler built its own client


def test_without_an_llm_the_handler_asks_get_llm_client_once(settings, monkeypatch):
    built = []
    monkeypatch.setattr(handler_module, "get_llm_client", lambda s: built.append(s) or FakeLlm())
    suppliers_client = httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(FakeSuppliers([])))

    make_handler(settings, suppliers_client, suppliers_client, load_distances(), load_amounts(), lambda: NOW)

    assert built == [settings]


def test_the_handler_still_lives_in_app_handler(settings):
    # test_health.py checks this module name; the graph must not change it.
    handler = build(settings, FakeSuppliers([]), FakeTrips(), FakeLlm())

    assert handler.__module__ == "app.handler"


def test_the_posted_offers_are_json_with_only_known_kinds(settings):
    _, trips = run(settings, FakeLlm(GOOD_ANSWER))

    for _, body in posted(trips):
        json.dumps(body)
        assert {o["kind"] for o in body["offers"]} <= {"ALTERNATIVE", "REFUND"}
