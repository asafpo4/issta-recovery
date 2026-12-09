"""The job handler: turns one job (one cancelled flight) into the offers of every case, and posts them.

The steps live in app/job_graph.py as a LangGraph graph (one run per job). This file only wires the graph:
it passes in the clients, the tables, the clock and the model client, and returns the function the consumer calls.

Steps: 1. CONTACT cases get an empty list;  2. distance of the airport -> tier and the amounts;  3. one search for
nearby seat blocks;  4. per OPEN case: candidates and ranking;  5. the allocation (the model chooses, the code
checks it, the deterministic allocate() is the fallback), then the holds;  6. post the offers, in case id order.

Failures: UnknownAirport or AmountsNotFound give every OPEN case an empty list and no search. SupplierError or
TripsError leave the handler unchanged: the consumer keeps the message and the queue delivers it again.
Holds already made stay held (PR 10 open item); a case already stored answers 200 duplicate.
"""

import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from functools import cache

import httpx2

from app.config import Settings
from app.job_graph import JobGraphDeps, build_graph
from app.jobs import Job
from app.llm import FakeLlm, LlmClient, get_llm_client
from app.rag import LawRetriever
from app.rules.amounts import AmountsTable
from app.rules.distances import DistanceTable
from app.tracing import NULL_TRACER, Tracer

logger = logging.getLogger(__name__)

RECURSION_LIMIT = 40  # the longest job path is about 16 node visits; the bound is explicit, not LangGraph's default
# The deploy smoke test (steps 18.6 and 18.7) sends a cancellation of a flight with this prefix. It is not a real
# flight number: the real ones are two letters or a digit and digits ("6H123", "565").
SMOKE_PREFIX = "SMK"


def is_smoke_flight(flight_number: str) -> bool:
    """True for a flight number that STARTS with SMK, in capitals. The ONLY place where this is decided.
    "6HSMK1" (SMK in the middle) and "smk001" (other capitals) are normal flights."""
    return flight_number.startswith(SMOKE_PREFIX)


def _no_seats(request: httpx2.Request) -> httpx2.Response:
    # A seat search finds nothing (so there is no candidate and no hold is ever asked for); anything else is "not found".
    if request.method == "GET" and request.url.path == "/seat-blocks/search":
        return httpx2.Response(200, json=[])
    return httpx2.Response(404, json={"detail": "smoke job: no seats"})


def smoke_suppliers_client() -> httpx2.Client:
    """The seat client of a smoke job: it answers from this function and never leaves the process (the host is
    ".invalid", which cannot be routed). So a smoke job can never hold a seat of a real flight, whatever its date."""
    return httpx2.Client(base_url="http://suppliers.invalid", transport=httpx2.MockTransport(_no_seats))


def make_handler(
    settings: Settings,
    suppliers_client: httpx2.Client,
    trips_client: httpx2.Client,
    distances: DistanceTable,
    amounts_table: AmountsTable,
    clock: Callable[[], datetime],
    llm: LlmClient | None = None,
    tracer: Tracer | None = None,
    retriever: LawRetriever | None = None,
) -> Callable[[Job], None]:
    """Returns the function the consumer calls for each job. Everything it needs is passed in, so tests can
    give it fake clients, a fixed clock and a FakeLlm. llm=None builds the client chosen by LLM_MODE (the
    service passes it explicitly, built once at start). tracer=None means tracing is off (app/tracing.py).
    retriever=None means no law passages: every case gets the fixed template and the model is not asked to explain."""
    tracer = tracer or NULL_TRACER
    deps = JobGraphDeps(
        internal_key=settings.internal_key.get_secret_value(),
        suppliers_client=suppliers_client,
        trips_client=trips_client,
        distances=distances,
        amounts_table=amounts_table,
        llm=tracer.wrap_llm(llm if llm is not None else get_llm_client(settings)),  # the model call = a generation
        tracer=tracer,
        retriever=retriever,
        explain_budget_seconds=settings.explain_budget_seconds,
    )
    graph = build_graph(deps)

    @cache  # built when the first smoke job comes, then reused: a service that never sees one never builds it
    def smoke_graph():
        # The same graph for a smoke job (SMK flight), with three things swapped: a model that is always unavailable
        # (an unscripted FakeLlm: the allocation falls back and the explanation uses the template), a seat client
        # with no seats (so no real hold), and no law search (so the RAGFlow machine is not needed). The trips client
        # is the real one: the offers of the smoke case are posted like any other.
        return build_graph(replace(
            deps, llm=tracer.wrap_llm(FakeLlm()), suppliers_client=smoke_suppliers_client(), retriever=None
        ))

    def handle(job: Job) -> None:
        # The graph is compiled once (above); each job is one run. The clock is read here, once, and travels in
        # the state. Exceptions of the nodes come out of invoke() unchanged. The whole run is one trace (the root
        # span); finish() adds the allocation source and reason from the final state.
        smoke = is_smoke_flight(job.flight.flight_number)
        if smoke:
            logger.info("disruption %s is a smoke job: no model, no seat search", job.disruption_id)  # no flight number
        with tracer.job_run(job) as run:
            run.finish((smoke_graph() if smoke else graph).invoke(
                {"job": job, "now": clock()}, config={"recursion_limit": RECURSION_LIMIT}))

    return handle
