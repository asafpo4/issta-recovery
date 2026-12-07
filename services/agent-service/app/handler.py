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

from collections.abc import Callable
from datetime import datetime

import httpx2

from app.config import Settings
from app.job_graph import JobGraphDeps, build_graph
from app.jobs import Job
from app.llm import LlmClient, get_llm_client
from app.rag import LawRetriever
from app.rules.amounts import AmountsTable
from app.rules.distances import DistanceTable
from app.tracing import NULL_TRACER, Tracer

RECURSION_LIMIT = 40  # the longest job path is about 16 node visits; the bound is explicit, not LangGraph's default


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
    graph = build_graph(JobGraphDeps(
        internal_key=settings.internal_key.get_secret_value(),
        suppliers_client=suppliers_client,
        trips_client=trips_client,
        distances=distances,
        amounts_table=amounts_table,
        llm=tracer.wrap_llm(llm if llm is not None else get_llm_client(settings)),  # the model call = a generation
        tracer=tracer,
        retriever=retriever,
        explain_budget_seconds=settings.explain_budget_seconds,
    ))

    def handle(job: Job) -> None:
        # The graph is compiled once (above); each job is one run. The clock is read here, once, and travels in
        # the state. Exceptions of the nodes come out of invoke() unchanged. The whole run is one trace (the root
        # span); finish() adds the allocation source and reason from the final state.
        with tracer.job_run(job) as run:
            run.finish(graph.invoke({"job": job, "now": clock()}, config={"recursion_limit": RECURSION_LIMIT}))

    return handle
