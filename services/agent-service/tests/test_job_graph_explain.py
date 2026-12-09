"""The explanation nodes of the job graph (PR 7.7): plan_explanations, explain, guardrail, finalize_explanations.

Same fakes as test_handler.py (FakeSuppliers, FakeTrips). The model is a FakeLlm with a script: its FIRST answer is
always the allocation (not JSON: the allocation falls back, which is fine here), the next ones are the explanations.
The law source is a FakeRetriever. No network, no real model.
"""

import logging

import httpx2
import pytest

from app import handler as handler_module
from app import job_graph
from app.explain import RETRY_HINTS
from app.handler import RECURSION_LIMIT, make_handler
from app.job_graph import JobGraphDeps, build_graph, search_query
from app.law import Passage, Situation, template_text
from app.llm import FakeLlm, LlmError
from app.explain_guardrail import check_explanation
from app.rag import FakeRetriever, RagError
from app.rules.amounts import load_amounts
from app.rules.distances import load_distances
from test_handler import KEY, NOW, FakeSuppliers, FakeTrips, case, job, real_blocks, real_job

ALLOCATION = LlmError("other")  # the first model call of every job fails (not retried): the fallback allocation is used
PASSAGES = [
    Passage("6(a)(2)", "A passenger whose flight was cancelled may choose a refund or a replacement flight."),
    Passage("6(c)", "No compensation is owed when the passenger was told long enough before the flight."),
]
GOOD = (
    "You can choose between a refund and a replacement flight, as you prefer [P1]. "
    "Compensation may be owed for each passenger, and it is not owed when you were told early enough [P2]."
)
BAD = "You can choose between a refund and a replacement flight [P1]. You get 600 back."  # a digit
FINAL_GOOD = "About your rights\n" + check_explanation(GOOD, PASSAGES).text
SECRET_PASSAGE = "SECRET-PASSAGE-TEXT"

OUTBOUND = Situation("outbound", True, True)
RETURN = Situation("return", True, True)


def two_outbound_cases():
    return job([case(1, 2), case(2, 1)])  # both outbound: one situation


def run(settings, llm, retriever, the_job=None, **graph_options):
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()
    suppliers_client = httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(suppliers))
    trips_client = httpx2.Client(base_url="http://127.0.0.1:8000", transport=httpx2.MockTransport(trips))
    make_handler(settings, suppliers_client, trips_client, load_distances(), load_amounts(), lambda: NOW,
                 llm=llm, retriever=retriever)(the_job or real_job())
    return trips


def explanation(trips, case_id):
    return trips.body(case_id).get("explanation")


class Clock:
    """A fake monotonic clock: every reading is `step` seconds after the one before."""

    def __init__(self, step):
        self.now, self.step = -step, step

    def __call__(self):
        self.now += self.step
        return self.now


def run_graph(llm, retriever, the_job=None, **deps_options):
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()
    suppliers_client = httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(suppliers))
    trips_client = httpx2.Client(base_url="http://127.0.0.1:8000", transport=httpx2.MockTransport(trips))
    config = deps_options.pop("config", None)
    deps = JobGraphDeps(internal_key=KEY, suppliers_client=suppliers_client, trips_client=trips_client,
                        distances=load_distances(), amounts_table=load_amounts(), llm=llm, retriever=retriever,
                        **deps_options)
    state = build_graph(deps).invoke({"job": the_job or real_job(), "now": NOW}, config)
    return trips, state


# ------------------------------------------------------------------ the model text is used when the guardrail accepts it
def test_a_good_first_try_gives_the_model_text_and_one_call_serves_two_cases(settings):
    llm, retriever = FakeLlm([ALLOCATION, GOOD]), FakeRetriever(PASSAGES)

    trips = run(settings, llm, retriever, two_outbound_cases())

    assert len(llm.prompts) == 2  # the allocation and ONE explanation for two cases in one situation
    assert explanation(trips, 1) == explanation(trips, 2) == FINAL_GOOD
    assert len(retriever.queries) == 1  # one search per situation
    assert "(section 6(a)(2))" in explanation(trips, 1) and "[P" not in explanation(trips, 1)


def test_the_prompt_of_the_explanation_has_the_passages_in_order(settings):
    llm = FakeLlm([ALLOCATION, GOOD])

    run(settings, llm, FakeRetriever(PASSAGES), two_outbound_cases())

    assert f"[P1] {PASSAGES[0].text}" in llm.prompts[1] and f"[P2] {PASSAGES[1].text}" in llm.prompts[1]
    assert "leg: outbound" in llm.prompts[1]


def test_bad_text_then_good_text_the_retry_works_with_two_calls(settings):
    llm = FakeLlm([ALLOCATION, BAD, GOOD])

    trips = run(settings, llm, FakeRetriever(PASSAGES), two_outbound_cases())

    assert len(llm.prompts) == 3  # allocation + the first try + the retry
    assert explanation(trips, 1) == FINAL_GOOD


def test_bad_text_twice_gives_the_template_with_two_calls_and_no_third(settings):
    llm = FakeLlm([ALLOCATION, BAD, BAD, GOOD])  # the good one must never be asked for

    trips = run(settings, llm, FakeRetriever(PASSAGES), two_outbound_cases())

    assert len(llm.prompts) == 3
    assert explanation(trips, 1) == explanation(trips, 2) == template_text(OUTBOUND)


def test_an_always_bad_model_makes_at_most_two_calls_per_situation(settings):
    llm = FakeLlm(BAD)  # the allocation gets it too, twice: not JSON, so the fallback is used

    trips = run(settings, llm, FakeRetriever(PASSAGES))  # the real job: two situations (outbound and return)

    assert len(llm.prompts) == 2 + 2 * 2
    assert explanation(trips, 1) == template_text(OUTBOUND) and explanation(trips, 2) == template_text(RETURN)


# ------------------------------------------------------------------ everything that makes it the template
def test_an_llm_error_gives_the_template_and_no_retry_and_no_call_for_the_other_situation(settings):
    llm = FakeLlm([ALLOCATION, LlmError("timeout"), GOOD, GOOD])

    trips = run(settings, llm, FakeRetriever(PASSAGES))  # two situations

    assert len(llm.prompts) == 2  # the allocation and ONE explanation call: the error stopped the model
    assert explanation(trips, 1) == template_text(OUTBOUND) and explanation(trips, 2) == template_text(RETURN)


def test_no_retriever_gives_the_template_and_no_explanation_call(settings):
    llm = FakeLlm([ALLOCATION, GOOD])

    trips = run(settings, llm, None)

    assert len(llm.prompts) == 1  # only the allocation
    assert explanation(trips, 1) == template_text(OUTBOUND) and explanation(trips, 2) == template_text(RETURN)


def test_a_rag_error_gives_the_template_and_stops_the_search(settings, caplog):
    caplog.set_level(logging.INFO)
    llm, retriever = FakeLlm([ALLOCATION, GOOD]), FakeRetriever(RagError("timeout"))

    trips = run(settings, llm, retriever)

    assert len(llm.prompts) == 1 and len(retriever.queries) == 1  # the first error stopped the search
    assert explanation(trips, 1) == template_text(OUTBOUND)
    assert "law search stopped: timeout" in caplog.text and "rag=error" in caplog.text


def test_an_unexpected_error_of_the_retriever_gives_the_template_for_everything(settings, caplog):
    class Broken:
        def search(self, query, top_k):
            raise RuntimeError(SECRET_PASSAGE)

    llm = FakeLlm([ALLOCATION, GOOD])

    trips = run(settings, llm, Broken())

    assert len(llm.prompts) == 1
    assert explanation(trips, 1) == template_text(OUTBOUND)
    assert "RuntimeError" in caplog.text and SECRET_PASSAGE not in caplog.text


def test_a_situation_without_passages_gets_the_template_and_the_other_one_the_model_text(settings):
    class NoReturnPassages:
        def __init__(self):
            self.queries = []

        def search(self, query, top_k):
            self.queries.append(query)
            return [] if "return flight" in query else PASSAGES

    llm, retriever = FakeLlm([ALLOCATION, GOOD]), NoReturnPassages()

    trips = run(settings, llm, retriever)

    assert len(llm.prompts) == 2
    assert explanation(trips, 1) == FINAL_GOOD and explanation(trips, 2) == template_text(RETURN)
    assert len(retriever.queries) == 2


def test_the_search_query_is_fixed_words_chosen_by_the_situation():
    assert search_query(OUTBOUND) == (
        "passenger rights after an airline cancellation: refund, replacement flight, compensation; compensation owed")
    assert search_query(Situation("return", False, False)) == (
        "passenger rights after an airline cancellation: refund, replacement flight, compensation; "
        "return flight of a round-trip ticket; no replacement flight offered; no compensation owed, exemption")


def test_the_queries_have_no_personal_data(settings):
    retriever = FakeRetriever(PASSAGES)

    run(settings, FakeLlm([ALLOCATION, GOOD, GOOD]), retriever)

    assert len(retriever.queries) == 2 and all(q.startswith("passenger rights after an airline") for q in retriever.queries)
    assert not any(ch.isdigit() for q in retriever.queries for ch in q)


# ------------------------------------------------------------------ the limits
def test_the_call_cap_stops_the_model(settings, monkeypatch):
    monkeypatch.setattr(job_graph, "MAX_EXPLAIN_CALLS", 1)
    llm = FakeLlm([ALLOCATION, GOOD, GOOD])

    trips = run(settings, llm, FakeRetriever(PASSAGES))  # two situations, one call allowed

    assert len(llm.prompts) == 2
    assert explanation(trips, 1) == FINAL_GOOD and explanation(trips, 2) == template_text(RETURN)


def test_the_time_budget_stops_the_model():
    llm = FakeLlm([ALLOCATION, GOOD, GOOD])

    trips, state = run_graph(llm, FakeRetriever(PASSAGES), monotonic=Clock(step=10), explain_budget_seconds=15)

    # readings: 0 (start), 10 (first call allowed), 20 (over the budget: no second call)
    assert len(llm.prompts) == 2
    assert trips.body(1)["explanation"] == FINAL_GOOD and trips.body(2)["explanation"] == template_text(RETURN)
    assert state["calls"] == 1


def test_a_clock_that_never_moves_does_not_stop_the_model():
    llm = FakeLlm([ALLOCATION, GOOD, GOOD])

    run_graph(llm, FakeRetriever(PASSAGES), monotonic=lambda: 5.0)

    assert len(llm.prompts) == 3


def test_the_loop_ends_inside_the_recursion_bound():
    # The longest path: 16 node visits (the explain loop twice). A bound of 18 is enough, and the graph ends.
    llm = FakeLlm(BAD)

    trips, state = run_graph(llm, FakeRetriever(PASSAGES), config={"recursion_limit": 18})

    assert state["attempt"] == 2 and state["calls"] == 4
    assert trips.body(1)["explanation"] == template_text(OUTBOUND)


def test_the_handler_gives_langgraph_an_explicit_recursion_limit(settings, monkeypatch):
    seen = []

    class RecordingGraph:
        def invoke(self, state, config=None):
            seen.append(config)
            return {}

    monkeypatch.setattr(handler_module, "build_graph", lambda deps: RecordingGraph())
    suppliers_client = httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(FakeSuppliers([])))

    make_handler(settings, suppliers_client, suppliers_client, load_distances(), load_amounts(), lambda: NOW,
                 llm=FakeLlm())(real_job())

    assert seen == [{"recursion_limit": 40}] and RECURSION_LIMIT == 40


def test_the_handler_passes_the_retriever_and_the_budget_to_the_graph(settings, monkeypatch):
    seen = []
    real = handler_module.build_graph
    monkeypatch.setattr(handler_module, "build_graph", lambda deps: seen.append(deps) or real(deps))
    retriever = FakeRetriever(PASSAGES)
    suppliers_client = httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(FakeSuppliers([])))

    make_handler(settings, suppliers_client, suppliers_client, load_distances(), load_amounts(), lambda: NOW,
                 llm=FakeLlm(), retriever=retriever)

    assert seen[0].retriever is retriever and seen[0].explain_budget_seconds == settings.explain_budget_seconds


# ------------------------------------------------------------------ the explanation never stops the offers
def test_a_guardrail_that_crashes_gives_templates_and_every_case_still_gets_its_offers(settings, monkeypatch, caplog):
    def crash(text, passages, situation=None):
        raise RuntimeError(SECRET_PASSAGE)

    monkeypatch.setattr(job_graph, "check_explanation", crash)

    trips = run(settings, FakeLlm([ALLOCATION, GOOD, GOOD]), FakeRetriever(PASSAGES))

    assert sorted(trips.ids()) == [1, 2, 3]
    assert explanation(trips, 1) == template_text(OUTBOUND) and explanation(trips, 2) == template_text(RETURN)
    assert [o["kind"] for o in trips.body(1)["offers"]] == ["ALTERNATIVE", "ALTERNATIVE", "REFUND"]
    assert "RuntimeError" in caplog.text and SECRET_PASSAGE not in caplog.text


def test_a_planning_failure_posts_the_offers_with_no_explanation(settings, monkeypatch):
    def crash(state):
        raise RuntimeError("bug")

    monkeypatch.setattr(job_graph, "situations_by_case", crash)

    trips = run(settings, FakeLlm([ALLOCATION]), FakeRetriever(PASSAGES))

    assert sorted(trips.ids()) == [1, 2, 3]
    assert "explanation" not in trips.body(1) and "explanation" not in trips.body(2)
    assert [o["kind"] for o in trips.body(1)["offers"]] == ["ALTERNATIVE", "ALTERNATIVE", "REFUND"]


def test_the_posts_with_no_offers_carry_no_explanation(settings):
    trips = run(settings, FakeLlm([ALLOCATION, GOOD, GOOD]), FakeRetriever(PASSAGES))

    assert trips.body(3) == {"offers": []}  # the CONTACT case

    unknown = run(settings, FakeLlm([ALLOCATION]), FakeRetriever(PASSAGES), job([case(1, 2)], airport="QQQ"))
    assert unknown.body(1) == {"offers": []}  # amounts unknown: empty lists, no search, no explanation


def test_a_redelivery_posts_the_same_explanation_again(settings):
    first = run(settings, FakeLlm([ALLOCATION, GOOD, GOOD]), FakeRetriever(PASSAGES))
    second = run(settings, FakeLlm([ALLOCATION, GOOD, GOOD]), FakeRetriever(PASSAGES))

    assert [b for _, _, b in first.requests] == [b for _, _, b in second.requests]


# ------------------------------------------------------------------ what is logged and what is posted
def test_the_log_has_counts_and_codes_only(settings, caplog):
    caplog.set_level(logging.DEBUG)
    secret_passages = [Passage("6(c)", SECRET_PASSAGE + " after notice"), PASSAGES[1]]

    run(settings, FakeLlm([ALLOCATION, BAD, GOOD]), FakeRetriever(secret_passages), two_outbound_cases())

    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("explanations:")]
    assert lines == ["explanations: model=1 template=0 calls=2 rag=ragflow rejected={digit:1}"]
    for text in (SECRET_PASSAGE, "You can choose", "You get 600", "passenger rights after", "re-book airline passengers"):
        assert text not in caplog.text


def test_every_posted_explanation_passes_the_trips_service_limits(settings):
    trips = run(settings, FakeLlm([ALLOCATION, GOOD, GOOD]), FakeRetriever(PASSAGES))

    for case_id in (1, 2):
        text = trips.body(case_id)["explanation"]
        assert 0 < len(text) <= 1500 and text.startswith("About your rights\n")
        assert all(" " <= c <= "~" or c == "\n" for c in text) and "<" not in text and ">" not in text


# ------------------------------------------------------------------ the retry says why (7.8b)
HINT_START = "Your previous answer was rejected"


def test_the_retry_prompt_has_the_hint_of_the_real_code_and_the_first_one_has_none(settings):
    llm = FakeLlm([ALLOCATION, BAD, GOOD])  # BAD has a digit

    run(settings, llm, FakeRetriever(PASSAGES), two_outbound_cases())

    first, second = llm.prompts[1], llm.prompts[2]
    assert HINT_START not in first
    assert f"because {RETRY_HINTS['digit']}." in second
    assert BAD not in second  # the previous answer is not put back


def test_only_the_rejected_situation_gets_a_hint(settings):
    llm = FakeLlm([ALLOCATION, GOOD, BAD, GOOD])  # outbound is accepted, return is rejected once

    run(settings, llm, FakeRetriever(PASSAGES))

    assert len(llm.prompts) == 4
    outbound, first_return, second_return = llm.prompts[1:]
    assert HINT_START not in outbound and HINT_START not in first_return
    assert "leg: return" in second_return and RETRY_HINTS["digit"] in second_return
