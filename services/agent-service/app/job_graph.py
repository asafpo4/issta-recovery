"""The job graph: the handler's steps as a LangGraph graph, one run per job.

LangGraph in four lines (this is all we use of it):
  - STATE: one dict that travels through the graph. Each node READS from it and returns ONLY the keys it changes;
    LangGraph writes those keys into the state (a key that is returned again is overwritten).
  - NODE: a plain function  state -> partial state. It holds no logic of its own: it calls the pure functions
    of the other modules (rules, ranking, allocation, holds).
  - EDGE: "after node A run node B".  CONDITIONAL EDGE: a small function looks at the state and returns the
    name of the next node. We use it exactly where the old handler returned early.
  - compile() turns the description into a runnable object. It is done ONCE; invoke(state) runs one job.
We use no checkpointer, so nothing is saved between runs: saving the plan is PR 10.

Why a graph at all: the steps are the same as before, but now each one is a named node, so the flow can be
drawn, tested by its edges, and traced step by step (6.5, Langfuse: one span per node, see app/tracing.py).

Failures: an exception raised inside a node leaves graph.invoke() unchanged (same class, nothing wrapped).
So SupplierError and TripsError still reach the consumer, which keeps the message on the queue.
The log has ids, counts and the allocation source and reason code. Never the key, a URL, an answer body, the
prompt, the model's answer or a flight number.
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from functools import partial
from typing import TypedDict

import httpx2
from langgraph.graph import END, START, StateGraph

from app.allocation import allocate, build_problem
from app.allocation_choice import AllocationChoice, choose_allocation
from app.candidates import fetch_nearby_blocks, find_candidates
from app.holding import CaseHolds, HoldResult, hold_allocation
from app.jobs import CaseInfo, Job
from app.llm import LlmClient
from app.llm_allocation import facts_from_ranked
from app.ranking import RankedCandidate, rank_candidates
from app.rules.amounts import AmountsNotFound, AmountsTable
from app.rules.cancellation import CancellationAmounts, cancellation_amounts
from app.rules.distances import DistanceTable, UnknownAirport
from app.rules.tiers import distance_tier
from app.suppliers import SeatBlock, hold_seats
from app.tracing import NULL_TRACER, Tracer
from app.trips import AlternativePayload, Offer, RefundPayload, post_offers

logger = logging.getLogger(__name__)

# Law 3(b)(2) and spec lines 20 and 31: a cause in the outbound flight refunds the whole ticket,
# a cause in the return flight refunds half of it. The compensation is not changed by the leg.
LEG_FACTOR = {"outbound": Decimal(1), "return": Decimal("0.5")}


def refund_offer(case: CaseInfo, amounts: CancellationAmounts, held: CaseHolds) -> RefundPayload:
    """The refund of a case. Its compensation follows the alternatives actually held (spec line 66):
    0 if ANY held alternative is exempt, else the band's full amount (0 for notice of 14 days or more).
    Half compensation (section 6(b)) is PR 9."""
    refund = (amounts.refund_amount * LEG_FACTOR[case.leg]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    exempt_held = any(option.candidate.exempt for option in held.options)
    compensation = Decimal(0) if exempt_held else amounts.compensation_amount
    return RefundPayload(refund_amount=refund, compensation_amount=compensation)


def alternative_offers(held: CaseHolds) -> list[Offer]:
    return [
        AlternativePayload(
            flight_number=option.candidate.block.flight_number,
            direction=option.candidate.block.direction,
            airport_code=option.candidate.block.airport_code,
            scheduled_time=option.candidate.block.scheduled_time,
            hold_id=option.hold_id,
            compensation_amount=option.candidate.compensation_amount,
            expires_at=option.expires_at,
        )
        for option in held.options
    ]


class JobState(TypedDict, total=False):
    """What travels between the nodes. total=False: a key exists only after the node that writes it has run.

    Input (written by handle()):  job, now
    split_cases:                  contact_cases, open_cases
    compute_amounts:              amounts_known, amounts
    search_blocks:                blocks
    rank:                         ranked
    choose:                       choice
    hold:                         held
    """

    job: Job
    now: datetime  # read ONCE per job, so every step of one job uses the same moment
    contact_cases: list[CaseInfo]  # sorted by case id
    open_cases: list[CaseInfo]  # sorted by case id
    amounts_known: bool  # False: unknown airport or no amounts for the year (the conditional edge reads it)
    amounts: dict[int, CancellationAmounts]  # case id -> amounts
    blocks: list[SeatBlock]  # the seat blocks near the cancelled flight (one search per job)
    ranked: dict[int, list[RankedCandidate]]  # case id -> candidates, best first
    choice: AllocationChoice  # the allocation to use, and where it came from (model or fallback)
    held: HoldResult  # the holds really made, every case listed


@dataclass(frozen=True)
class JobGraphDeps:
    """Everything the nodes need from outside. Passed in, so tests give fakes and a fixed clock never matters here."""

    internal_key: str
    suppliers_client: httpx2.Client
    trips_client: httpx2.Client
    distances: DistanceTable
    amounts_table: AmountsTable
    llm: LlmClient  # built once by the caller (get_llm_client), never here
    tracer: Tracer = NULL_TRACER  # tracing is off unless the caller passes one (6.5)


def build_graph(deps: JobGraphDeps):
    """The compiled graph. The nodes are closures over deps: the clients are NOT put in the state."""

    def post(job: Job, case: CaseInfo, offers: list[Offer]) -> None:
        # The request id is the same for every try of the same case, so trips-service logs can be matched.
        post_offers(deps.trips_client, deps.internal_key, case.case_id, offers,
                    f"d{job.disruption_id}-c{case.case_id}")

    # ---------------------------------------------------------------- nodes
    def split_cases(state: JobState) -> JobState:
        # CONTACT and OPEN cases are handled differently, and both lists are sorted so the order of every
        # call (and so every test) is the same on each run.
        job = state["job"]
        contact = sorted((c for c in job.cases if c.status == "CONTACT"), key=lambda c: c.case_id)
        open_cases = sorted((c for c in job.cases if c.status == "OPEN"), key=lambda c: c.case_id)
        logger.info("job started: disruption %s, %s open cases, %s contact cases",
                    job.disruption_id, len(open_cases), len(contact))
        return {"contact_cases": contact, "open_cases": open_cases}

    def post_contact(state: JobState) -> JobState:
        # No planning and no holds for a CONTACT case: an empty list tells trips-service to send the contact
        # email. It is first, so these cases are served even if a later step fails.
        for case in state["contact_cases"]:
            post(state["job"], case, [])
        return {}

    def compute_amounts(state: JobState) -> JobState:
        # The refund and compensation amounts need the distance tier. If the airport or the year is unknown the
        # amounts are unknown, and the job must not guess: the next node posts empty lists instead.
        job = state["job"]
        try:
            tier = distance_tier(deps.distances.km(job.flight.airport_code))
            amounts = {
                c.case_id: cancellation_amounts(c.passenger_count, tier, job.notice_at, job.flight.scheduled_time,
                                                deps.amounts_table)
                for c in state["open_cases"]
            }
        except (UnknownAirport, AmountsNotFound) as exc:
            logger.warning("amounts unknown (%s): disruption %s, %s open cases get no offers",
                           type(exc).__name__, job.disruption_id, len(state["open_cases"]))
            return {"amounts_known": False}
        return {"amounts_known": True, "amounts": amounts}

    def post_no_offers(state: JobState) -> JobState:
        # Every OPEN case gets an empty list (trips-service makes it CONTACT). No search, no hold, no model.
        for case in state["open_cases"]:
            post(state["job"], case, [])
        return {}

    def search_blocks(state: JobState) -> JobState:
        # One search for the whole job, not one per case: all cases are about the same flight.
        return {"blocks": fetch_nearby_blocks(deps.suppliers_client, state["job"].flight, state["now"])}

    def rank(state: JobState) -> JobState:
        # The legal rules, in code: which flights may be offered to each case, and in what order.
        job, now = state["job"], state["now"]
        ranked = {
            c.case_id: rank_candidates(
                job.flight,
                find_candidates(job.flight, c.passenger_count, state["blocks"], now),
                state["amounts"][c.case_id],
            )
            for c in state["open_cases"]
        }
        return {"ranked": ranked}

    def choose(state: JobState) -> JobState:
        # The AI step. The model only CHOOSES among the candidates the rules approved; choose_allocation checks
        # its answer in code and falls back to allocate() when anything is wrong. build_problem failing is a
        # bug in our data, not a model failure: it leaves the node, as it always did.
        problem = build_problem(state["open_cases"], state["ranked"])
        try:
            facts = facts_from_ranked(state["ranked"])
        except ValueError:
            # The facts for the prompt cannot be made: that is a failure of the model path, not of the job.
            choice = AllocationChoice(allocation=allocate(problem), source="fallback", reason="prompt_error")
        else:
            choice = choose_allocation(problem, facts, deps.llm)
        # Only the source and the reason code: never the prompt, the answer or a flight.
        logger.info("allocation source=%s reason=%s", choice.source, choice.reason or "none")
        return {"choice": choice}

    def hold(state: JobState) -> JobState:
        # Holds are made AFTER the allocation is final. A hold that fails with 409 moves to the case's next
        # candidate (holding.py); a supplier error leaves here and nothing is released (PR 10).
        held = hold_allocation(
            state["choice"].allocation, state["open_cases"], state["ranked"],
            partial(hold_seats, deps.suppliers_client), state["now"],
        )
        return {"held": held}

    def post_offers_node(state: JobState) -> JobState:
        by_id = {c.case_id: c for c in state["open_cases"]}
        for held in state["held"].cases:  # sorted by case id
            case = by_id[held.case_id]
            post(state["job"], case, alternative_offers(held) + [refund_offer(case, state["amounts"][case.case_id], held)])
        logger.info("job done: disruption %s, %s holds", state["job"].disruption_id,
                    sum(len(h.options) for h in state["held"].cases))
        return {}

    # ---------------------------------------------------------------- conditional edges
    def after_contact(state: JobState) -> str:
        # Where the old handler did "if not open_cases: return": with no OPEN case there is nothing to plan.
        return "has_open" if state["open_cases"] else "none"

    def after_amounts(state: JobState) -> str:
        # Where the old handler did "except (UnknownAirport, AmountsNotFound): ...; return".
        return "known" if state["amounts_known"] else "unknown"

    # ---------------------------------------------------------------- wiring
    graph = StateGraph(JobState)

    def add(name: str, node) -> None:
        # Each node goes through the tracer: a span per node. With tracing off this adds the node unchanged.
        graph.add_node(name, deps.tracer.wrap_node(name, node))

    add("split_cases", split_cases)
    add("post_contact", post_contact)
    add("compute_amounts", compute_amounts)
    add("post_no_offers", post_no_offers)
    add("search_blocks", search_blocks)
    add("rank", rank)
    add("choose", choose)
    add("hold", hold)
    add("post_offers", post_offers_node)

    graph.add_edge(START, "split_cases")
    graph.add_edge("split_cases", "post_contact")
    # add_conditional_edges(from, router, {router answer: next node})
    graph.add_conditional_edges("post_contact", after_contact, {"has_open": "compute_amounts", "none": END})
    graph.add_conditional_edges("compute_amounts", after_amounts, {"known": "search_blocks", "unknown": "post_no_offers"})
    graph.add_edge("post_no_offers", END)
    graph.add_edge("search_blocks", "rank")
    graph.add_edge("rank", "choose")
    graph.add_edge("choose", "hold")
    graph.add_edge("hold", "post_offers")
    graph.add_edge("post_offers", END)
    return graph.compile()
