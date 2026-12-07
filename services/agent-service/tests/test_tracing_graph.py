"""Langfuse tracing (6.5) wired into the real job graph, the handler and the lifespan. No network.

The fakes (FakeSuppliers, FakeTrips, the real flight 565 numbers) are the ones of test_handler.py; the model
answers are the ones of test_job_graph.py. Spans go to an in-memory exporter, except in the two tests that
prove a broken exporter and a dead Langfuse host cannot hurt a job (loopback only).
"""

import re
import time

import boto3
import httpx2
import pytest
from fastapi.testclient import TestClient
from langfuse import Langfuse
from moto import mock_aws
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

import app.main as main_module
from app.handler import make_handler
from app.llm import FakeLlm
from app.rules.amounts import load_amounts
from app.rules.distances import load_distances
from app.suppliers import SupplierError
from app.tracing import NULL_TRACER, LangfuseTracer
from test_handler import KEY, NOW, FakeSuppliers, FakeTrips, case, job, real_blocks, real_job
from test_job_graph import GOOD_ANSWER
from test_tracing import bedrock_with_replies, converse_body
from tracing_helpers import (
    SECRET_KEY,
    attr,
    everything_exported,
    input_of,
    make_traced,
    output_of,
    traced,  # noqa: F401  (a fixture, imported so pytest finds it)
)


def run_job(settings, tracer, llm, the_job=None, suppliers=None, trips=None):
    suppliers = suppliers or FakeSuppliers(real_blocks())
    trips = trips or FakeTrips()
    suppliers_client = httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(suppliers))
    trips_client = httpx2.Client(base_url="http://127.0.0.1:8000", transport=httpx2.MockTransport(trips))
    handler = make_handler(settings, suppliers_client, trips_client, load_distances(), load_amounts(),
                           lambda: NOW, llm=llm, tracer=tracer)
    handler(the_job or real_job())
    return suppliers, trips


def names(spans):
    return sorted(s.name for s in spans)


# ------------------------------------------------------------------ tracing off: identical to today
@pytest.mark.parametrize("answer", [GOOD_ANSWER, None])
def test_tracing_on_gives_exactly_the_same_offers_and_holds_as_tracing_off(settings, traced, answer):
    off_suppliers, off_trips = run_job(settings, NULL_TRACER, FakeLlm(answer))
    on_suppliers, on_trips = run_job(settings, traced.tracer, FakeLlm(answer))

    assert [(c, b) for c, _, b in on_trips.requests] == [(c, b) for c, _, b in off_trips.requests]
    assert on_suppliers.hold_calls == off_suppliers.hold_calls


def test_a_handler_built_without_a_tracer_works_as_before(settings):
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()
    suppliers_client = httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(suppliers))
    trips_client = httpx2.Client(base_url="http://127.0.0.1:8000", transport=httpx2.MockTransport(trips))

    make_handler(settings, suppliers_client, trips_client, load_distances(), load_amounts(), lambda: NOW,
                 llm=FakeLlm(GOOD_ANSWER))(real_job())

    assert sorted(trips.ids()) == [1, 2, 3]  # the CONTACT case (3) is posted first


# ------------------------------------------------------------------ the trace of a whole job
def test_one_trace_with_a_root_a_span_per_node_and_the_generation_under_choose(settings, traced):
    llm = FakeLlm(GOOD_ANSWER)

    run_job(settings, traced.tracer, llm)

    spans = traced.spans()
    assert names(spans) == sorted([
        "disruption-job", "split_cases", "post_contact", "compute_amounts", "search_blocks", "rank", "choose",
        "allocation-model", "hold", "plan_explanations", "finalize_explanations", "post_offers", "load_plan",
        "save_plan",
    ])  # no post_no_offers: the amounts were known. No explain and no guardrail: there is no retriever (template only)
    assert len({s.context.trace_id for s in spans}) == 1
    root = traced.named("disruption-job")
    for span in spans:
        if span.name == "allocation-model":
            assert span.parent.span_id == traced.named("choose").context.span_id
        elif span is not root:
            assert span.parent.span_id == root.context.span_id
    assert attr(root, "session.id") == "disruption-3"
    assert attr(root, "langfuse.environment") == "test"


def test_the_numbers_of_every_span_for_the_real_flight_565_job(settings, traced):
    run_job(settings, traced.tracer, FakeLlm(GOOD_ANSWER))

    root = traced.named("disruption-job")
    assert input_of(root) == {
        "disruption_id": 3, "flight_number": "565", "direction": "D", "airport_code": "ATH",
        "scheduled_time": "2026-12-03T16:20:00Z", "notice_at": "2026-11-30T16:20:00Z",
        "open_cases": 2, "contact_cases": 1, "passengers": 4,
    }
    # Both first choices are the exempt 569 and nobody has a hotel: all four totals are 0.
    totals = {"fallback_hotel_cost": 0.0, "model_hotel_cost": 0.0,
              "fallback_total_cost": 0.0, "model_total_cost": 0.0}
    assert output_of(root) == {"allocation_source": "model", "allocation_reason": "none", "holds": 4, **totals}
    assert attr(root, "langfuse.observation.metadata.allocation_source") == "model"
    assert output_of(traced.named("split_cases")) == {"open": 2, "contact": 1}
    assert output_of(traced.named("post_contact")) == {"posted": 1}
    assert output_of(traced.named("compute_amounts")) == {"amounts_known": True}
    assert output_of(traced.named("search_blocks")) == {"blocks": 4}
    assert input_of(traced.named("rank")) == {"open": 2, "blocks": 4}
    assert output_of(traced.named("rank")) == {"candidates_per_case": {"1": 4, "2": 4}}
    assert input_of(traced.named("choose")) == {"cases": 2, "candidates": 8}
    assert output_of(traced.named("choose")) == {
        "source": "model", "reason": "none", "attempts": 1, "cases_with_option": 2, **totals,
    }
    assert input_of(traced.named("hold")) == {"cases_with_option": 2}
    assert output_of(traced.named("hold")) == {"holds": 4, "cases_without_option": 0}
    assert output_of(traced.named("post_offers")) == {"posted": 2, "offers_total": 6}


def test_the_generation_has_the_prompt_and_the_answer(settings, traced):
    llm = FakeLlm(GOOD_ANSWER)

    run_job(settings, traced.tracer, llm)

    generation = traced.named("allocation-model")
    assert generation.attributes["langfuse.observation.input"] == llm.prompts[0]
    assert generation.attributes["langfuse.observation.output"] == GOOD_ANSWER
    assert attr(generation, "langfuse.observation.type") == "generation"


def test_a_model_that_is_unavailable_shows_fallback_and_the_reason_code(settings, traced):
    run_job(settings, traced.tracer, FakeLlm())  # no script: the model counts as unavailable

    root = traced.named("disruption-job")
    assert attr(root, "langfuse.observation.metadata.allocation_source") == "fallback"
    assert attr(root, "langfuse.observation.metadata.allocation_reason") == "llm_error:other"
    assert output_of(traced.named("choose"))["reason"] == "llm_error:other"
    generation = traced.named("allocation-model")
    assert attr(generation, "langfuse.observation.level") == "ERROR"
    assert attr(generation, "langfuse.observation.status_message").startswith("model call failed: other")


def test_a_bad_answer_shows_the_reason_code_of_the_guardrail(settings, traced):
    run_job(settings, traced.tracer, FakeLlm("not json at all"))

    assert output_of(traced.named("choose"))["reason"] == "parse_error"
    assert attr(traced.named("disruption-job"), "langfuse.observation.metadata.allocation_reason") == "parse_error"


def test_a_prompt_error_has_a_choose_span_and_no_generation(settings, traced, monkeypatch):
    def broken(ranked):
        raise ValueError("a flight is listed twice in one case")

    monkeypatch.setattr("app.job_graph.facts_from_ranked", broken)

    run_job(settings, traced.tracer, FakeLlm(GOOD_ANSWER))

    assert "allocation-model" not in names(traced.spans())
    assert output_of(traced.named("choose"))["reason"] == "prompt_error"


def test_a_real_bedrock_client_gives_tokens_on_the_generation_under_choose(settings, traced):
    inner = bedrock_with_replies([(200, {}, converse_body(GOOD_ANSWER, {"inputTokens": 400, "outputTokens": 40,
                                                                         "totalTokens": 440}))])

    run_job(settings, traced.tracer, inner)

    generation = traced.named("allocation-model")
    assert attr(generation, "langfuse.observation.usage_details") == {"input": 400, "output": 40, "total": 440}
    assert attr(generation, "langfuse.observation.model.name") == "amazon.nova-pro-v1:0"
    assert generation.parent.span_id == traced.named("choose").context.span_id
    assert attr(traced.named("disruption-job"), "langfuse.observation.metadata.allocation_source") == "model"


def test_an_unknown_airport_takes_the_no_offers_branch(settings, traced):
    run_job(settings, traced.tracer, FakeLlm(GOOD_ANSWER), job([case(1, 2), case(2, 1)], airport="ZZZ"))

    assert names(traced.spans()) == sorted(
        ["disruption-job", "split_cases", "post_contact", "load_plan", "compute_amounts", "post_no_offers"])
    assert output_of(traced.named("compute_amounts")) == {"amounts_known": False}
    assert output_of(traced.named("post_no_offers")) == {"posted": 2}
    assert attr(traced.named("disruption-job"), "langfuse.observation.metadata.allocation_source") == "none"


def test_a_job_with_only_contact_cases_ends_after_post_contact(settings, traced):
    run_job(settings, traced.tracer, FakeLlm(GOOD_ANSWER), job([case(3, 1, status="CONTACT")]))

    assert names(traced.spans()) == sorted(["disruption-job", "split_cases", "post_contact"])


# ------------------------------------------------------------------ PRIVACY: what is really exported
SENTINEL_BOOKING = 987000
SENTINEL_PRICE = "123456.78"

# Every attribute key a span of ours may have. Anything else fails the test and must be looked at by a person.
ALLOWED_KEYS = {
    "langfuse.internal.is_app_root",
    "langfuse.environment",
    # The Langfuse SDK fills this from CI environment variables (a commit id), not personal data.
    "langfuse.release",
    "langfuse.trace.name",
    "langfuse.trace.tags",
    "session.id",
    "langfuse.observation.type",
    "langfuse.observation.input",
    "langfuse.observation.output",
    "langfuse.observation.level",
    "langfuse.observation.status_message",
    "langfuse.observation.model.name",
    "langfuse.observation.usage_details",
}
ALLOWED_PREFIXES = ("langfuse.trace.metadata.", "langfuse.observation.metadata.")


def sentinel_job():
    cases = [case(1, 2), case(2, 1, leg="return"), case(3, 1, status="CONTACT")]
    for entry in cases:
        entry["booking_id"] = SENTINEL_BOOKING + entry["case_id"]
        entry["package_price"] = SENTINEL_PRICE
    return job(cases)


def assert_nothing_private(spans):
    text = everything_exported(spans)
    assert str(SENTINEL_BOOKING) not in text  # booking ids
    assert SENTINEL_PRICE not in text  # prices
    assert KEY not in text and SECRET_KEY not in text  # keys
    assert not re.search(r"https?://", text)  # URLs
    assert "127.0.0.1" not in text
    assert "@" not in text  # emails
    assert "Bearer" not in text and "X-Internal-Key" not in text
    # (the word "booking" is in the prompt's instructions; the FIELDS and values must not be anywhere)
    assert "booking_id" not in text and "package_price" not in text
    assert "Traceback" not in text and ".py" not in text  # stack traces and file paths
    keys = {key for span in spans for key in span.attributes}
    unexpected = {k for k in keys if k not in ALLOWED_KEYS and not k.startswith(ALLOWED_PREFIXES)}
    assert unexpected == set()
    assert all(e.name != "exception" for span in spans for e in span.events)


@pytest.mark.parametrize("answer", [GOOD_ANSWER, None, "not json"])
def test_a_full_job_exports_nothing_private(settings, traced, answer):
    run_job(settings, traced.tracer, FakeLlm(answer), sentinel_job())

    assert_nothing_private(traced.spans())


def test_the_other_branches_export_nothing_private(settings, traced):
    run_job(settings, traced.tracer, FakeLlm(GOOD_ANSWER), sentinel_job())
    run_job(settings, traced.tracer, FakeLlm(GOOD_ANSWER), job([case(1, 2)], airport="ZZZ"))
    run_job(settings, traced.tracer, FakeLlm(GOOD_ANSWER), job([case(3, 1, status="CONTACT")]))

    assert_nothing_private(traced.spans())


@pytest.mark.parametrize("failure", ["search", "hold", "trips"])
def test_a_failing_job_leaves_unchanged_and_exports_only_class_names(settings, traced, failure):
    suppliers = FakeSuppliers(real_blocks(), search_status=503 if failure == "search" else 200,
                              hold_status=500 if failure == "hold" else None)
    trips = FakeTrips(status_by_case={1: 500}) if failure == "trips" else FakeTrips()

    with pytest.raises((SupplierError, Exception)) as exc:
        run_job(settings, traced.tracer, FakeLlm(GOOD_ANSWER), sentinel_job(), suppliers, trips)

    assert type(exc.value).__name__ in {"SupplierError", "TripsError"}
    spans = traced.spans()
    assert_nothing_private(spans)
    assert attr(traced.named("disruption-job"), "langfuse.observation.status_message") == type(exc.value).__name__
    assert "SECRET-BODY-TEXT" not in everything_exported(spans)


# ------------------------------------------------------------------ tracing never breaks a job
class BrokenExporter(SpanExporter):
    def export(self, spans):
        raise RuntimeError("the exporter is broken")

    def shutdown(self):
        pass


def test_an_exporter_that_raises_does_not_hurt_the_job(settings):
    broken = make_traced(exporter=BrokenExporter())
    try:
        _, trips = run_job(settings, broken.tracer, FakeLlm(GOOD_ANSWER))
        broken.client.flush()  # the export fails here, in the SDK's own thread
    finally:
        broken.client.shutdown()

    assert sorted(trips.ids()) == [1, 2, 3]  # the CONTACT case (3) is posted first


def test_a_dead_langfuse_host_does_not_hurt_the_job_or_the_shutdown(settings):
    # A closed loopback port with the REAL exporter: the sending fails in the background thread. Only what
    # must hold is asserted (no exception, the offers are posted), with a generous bound, not a tight time.
    client = Langfuse(public_key="pk-lf-test-dead-host-0001", secret_key=SECRET_KEY, base_url="http://127.0.0.1:9",
                      tracer_provider=TracerProvider(), timeout=1)
    tracer = LangfuseTracer(client)
    started = time.monotonic()

    _, trips = run_job(settings, tracer, FakeLlm(GOOD_ANSWER))
    tracer.shutdown()

    assert sorted(trips.ids()) == [1, 2, 3]  # the CONTACT case (3) is posted first
    assert time.monotonic() - started < 15


def test_a_tracer_whose_calls_all_fail_does_not_hurt_the_job(settings, traced, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("langfuse is broken")

    monkeypatch.setattr(traced.client, "start_as_current_observation", broken)

    _, trips = run_job(settings, traced.tracer, FakeLlm(GOOD_ANSWER))

    assert sorted(trips.ids()) == [1, 2, 3]  # the CONTACT case (3) is posted first


# ------------------------------------------------------------------ the lifespan
class SpyTracer:
    def __init__(self, events):
        self.events = events

    def wrap_node(self, name, fn):
        return fn

    def wrap_llm(self, llm):
        return llm

    def job_run(self, job):
        return NULL_TRACER.job_run(job)

    def shutdown(self):
        self.events.append("tracer.shutdown")


def test_the_lifespan_builds_the_tracer_once_and_shuts_it_down_after_the_consumer(monkeypatch):
    events, built = [], []
    spy = SpyTracer(events)
    original_stop = main_module.Consumer.stop

    def stop(self):
        events.append("consumer.stop")
        original_stop(self)

    def build(settings):
        built.append(settings)
        return spy

    monkeypatch.setattr(main_module, "get_tracer", build)
    monkeypatch.setattr(main_module.Consumer, "stop", stop)
    with mock_aws():
        sqs = boto3.client("sqs", region_name="us-east-1")
        monkeypatch.setattr(main_module, "get_sqs_client", lambda settings: sqs)

        with TestClient(main_module.app):
            assert events == []  # not shut down while the service runs

    assert len(built) == 1
    assert events == ["consumer.stop", "tracer.shutdown"]


# ------------------------------------------------------------------ the explanation nodes (PR 7.8)
from app.law import Passage  # noqa: E402
from app.rag import FakeRetriever  # noqa: E402
from test_job_graph_explain import BAD, GOOD, PASSAGES  # noqa: E402


def run_with_explanation(settings, tracer, llm, retriever, the_job=None):
    suppliers_client = httpx2.Client(base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(FakeSuppliers(real_blocks())))
    trips = FakeTrips()
    trips_client = httpx2.Client(base_url="http://127.0.0.1:8000", transport=httpx2.MockTransport(trips))
    make_handler(settings, suppliers_client, trips_client, load_distances(), load_amounts(), lambda: NOW,
                 llm=llm, tracer=tracer, retriever=retriever)(the_job or real_job())
    return trips


def spans_named(traced, name):
    return sorted((s for s in traced.spans() if s.name == name), key=lambda s: s.start_time)


def test_the_numbers_of_the_explanation_spans_for_a_good_first_try(settings, traced):
    run_with_explanation(settings, traced.tracer, FakeLlm([GOOD_ANSWER, GOOD, GOOD]), FakeRetriever(PASSAGES))

    plan = traced.named("plan_explanations")
    assert input_of(plan) == {"cases": 2, "situations": 2}
    assert output_of(plan) == {"with_passages": 2, "rag": "ragflow"}
    assert input_of(traced.named("explain")) == {"pending": 2, "attempt": 1}
    assert output_of(traced.named("explain")) == {"drafted": 2, "llm_errors": 0}
    assert input_of(traced.named("guardrail")) == {"drafts": 2}
    assert output_of(traced.named("guardrail")) == {"accepted": 2, "rejected": 0, "reasons": {}}
    assert input_of(traced.named("finalize_explanations")) == {"pending": 0}
    assert output_of(traced.named("finalize_explanations")) == {"model": 2, "template": 0}


def test_a_retry_gives_two_explain_and_two_guardrail_spans(settings, traced):
    # situation 1 (outbound): bad then good. Situation 2 (return): good at once.
    llm = FakeLlm([GOOD_ANSWER, BAD, GOOD, GOOD])

    run_with_explanation(settings, traced.tracer, llm, FakeRetriever(PASSAGES))

    guardrails = spans_named(traced, "guardrail")
    assert [output_of(s) for s in guardrails] == [
        {"accepted": 1, "rejected": 1, "reasons": {"digit": 1}},
        {"accepted": 1, "rejected": 0, "reasons": {}},
    ]
    explains = spans_named(traced, "explain")
    assert [input_of(s) for s in explains] == [{"pending": 2, "attempt": 1}, {"pending": 1, "attempt": 2}]
    assert output_of(traced.named("finalize_explanations")) == {"model": 2, "template": 0}


def test_the_explanation_generations_are_under_the_explain_spans(settings, traced):
    run_with_explanation(settings, traced.tracer, FakeLlm([GOOD_ANSWER, GOOD, GOOD]), FakeRetriever(PASSAGES))

    explain = traced.named("explain")
    generations = [s for s in traced.spans() if s.name == "allocation-model" and s.parent.span_id == explain.context.span_id]
    assert len(generations) == 2  # the generation has the name of the model call: the parent tells which step


def test_without_a_retriever_only_the_plan_and_the_finalize_spans_run(settings, traced):
    run_with_explanation(settings, traced.tracer, FakeLlm([GOOD_ANSWER]), None)

    assert not [s for s in traced.spans() if s.name in ("explain", "guardrail")]
    assert output_of(traced.named("plan_explanations")) == {"with_passages": 0, "rag": "none"}
    assert output_of(traced.named("finalize_explanations")) == {"model": 0, "template": 2}


def test_a_rag_error_is_traced_as_the_word_error(settings, traced):
    from app.rag import RagError

    run_with_explanation(settings, traced.tracer, FakeLlm([GOOD_ANSWER]), FakeRetriever(RagError("timeout")))

    assert output_of(traced.named("plan_explanations")) == {"with_passages": 0, "rag": "error"}


def test_a_full_job_with_an_explanation_exports_nothing_private(settings, traced):
    run_with_explanation(settings, traced.tracer, FakeLlm([GOOD_ANSWER, GOOD, BAD, BAD]), FakeRetriever(PASSAGES), sentinel_job())

    assert_nothing_private(traced.spans())  # the closed list of attribute names, no key, URL, email or id


def test_decoys_in_the_passages_and_the_model_text_are_in_no_node_span(settings, traced):
    # A traveler name, an email, a passage text and a model text, as decoys. The generation spans carry the
    # prompt and the answer of the model call (as for the allocation: that is how the model call is traced), so
    # this test looks at everything else: the root and the node spans. No attribute of them may hold a decoy,
    # and the final explanation (which is posted to trips-service, not traced) is in none of them.
    name, email = "Dana-Decoy", "dana.decoy@example.com"
    passages = [Passage("6(a)(2)", f"PASSAGE-DECOY {name} {email} may choose a refund."), PASSAGES[1]]
    model_text = GOOD + " MODELDECOY"
    trips = run_with_explanation(settings, traced.tracer, FakeLlm([GOOD_ANSWER, model_text, model_text]),
                                 FakeRetriever(passages))

    final = trips.body(1)["explanation"]
    assert "MODELDECOY" in final  # the decoy really went through to the posted text
    spans = traced.spans()
    others = [s for s in spans if s.attributes.get("langfuse.observation.type") != "generation"]
    assert others
    text = everything_exported(others)
    for decoy in ("PASSAGE-DECOY", name, email, "MODELDECOY", final, "(section 6"):
        assert decoy not in text, decoy
    for line in final.splitlines()[1:]:
        assert line not in text
    keys = {key for span in spans for key in span.attributes}
    assert {k for k in keys if k not in ALLOWED_KEYS and not k.startswith(ALLOWED_PREFIXES)} == set()
