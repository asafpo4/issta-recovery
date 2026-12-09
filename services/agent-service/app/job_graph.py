"""The job graph: the handler's steps as a LangGraph graph, one run per job.

LangGraph in four lines (this is all we use of it):
  - STATE: one dict that travels through the graph. Each node READS from it and returns ONLY the keys it changes;
    LangGraph writes those keys into the state (a key that is returned again is overwritten).
  - NODE: a plain function  state -> partial state. It holds no logic of its own: it calls the pure functions
    of the other modules (rules, ranking, allocation, holds).
  - EDGE: "after node A run node B".  CONDITIONAL EDGE: a small function looks at the state and returns the
    name of the next node. We use it exactly where the old handler returned early.
  - compile() turns the description into a runnable object. It is done ONCE; invoke(state) runs one job.
We use no checkpointer. What a retry needs is saved in trips-service instead: load_plan reads the plan and the
cases that are still OPEN, save_plan stores a new plan before the first hold (app/saved_plan.py).

Why a graph at all: the steps are the same as before, but now each one is a named node, so the flow can be
drawn, tested by its edges, and traced step by step (6.5, Langfuse: one span per node, see app/tracing.py).

The explanation (PR 7.7) sits between hold and post_offers, in four nodes:
  plan_explanations -> explain -> guardrail -> (retry once) -> finalize_explanations.
One explanation serves every case in the same Situation (leg, replacement flights or not, compensation or not):
the text has no facts, so it is the same for all of them. The model's text is used only if the code guardrail
accepts it; otherwise the fixed template (app/law.py) is used. Nothing in these four nodes can stop post_offers.

Failures: an exception raised inside a node leaves graph.invoke() unchanged (same class, nothing wrapped).
So SupplierError and TripsError still reach the consumer, which keeps the message on the queue.
The log has ids, counts and the allocation source and reason code. Never the key, a URL, an answer body, the
prompt, the model's answer or a flight number.
"""

import json
import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from functools import partial
from typing import Literal, TypedDict

import httpx2
from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from app.allocation import Allocation, FlightKey, allocate, build_problem
from app.allocation_choice import AllocationChoice, choose_allocation
from app.candidates import fetch_nearby_blocks, find_candidates
from app.explain import Draft, explain_once
from app.explain_guardrail import check_explanation
from app.holding import BEFORE_DELAYED_FLIGHT_MARGIN, CaseHolds, HoldResult, hold_allocation
from app.jobs import CaseInfo, Job
from app.law import Passage, Situation, situation_of, template_text
from app.llm import LlmClient, LlmError
from app.llm_allocation import facts_from_ranked
from app.priority import add_costs, case_facts, hotel_outcome, sort_by_cost, stake
from app.rag import MAX_PASSAGES, FileRetriever, LawRetriever, RagError
from app.ranking import RankedCandidate, rank_candidates
from app.rules.amounts import AmountsNotFound, AmountsTable
from app.rules.cancellation import CancellationAmounts, cancellation_amounts
from app.rules.delay import delay_amounts
from app.rules.distances import DistanceTable, UnknownAirport
from app.rules.hotel import HotelOutcome, outcome_for_flight, outcome_for_refund, within_cap
from app.rules.tiers import distance_tier
from app.saved_plan import SavedPlan
from app.suppliers import SeatBlock, get_seat_block, hold_seats
from app.tracing import NULL_TRACER, Tracer
from app.trips import (
    AlternativePayload,
    HotelPayload,
    Offer,
    RefundPayload,
    TripsError,
    get_plan,
    post_offers,
    save_plan,
)

logger = logging.getLogger(__name__)

# Law 3(b)(2) and spec lines 20 and 31: a cause in the outbound flight refunds the whole ticket,
# a cause in the return flight refunds half of it. The compensation is not changed by the leg.
LEG_FACTOR = {"outbound": Decimal(1), "return": Decimal("0.5")}

# The explanation (7.7). At most 2 rounds (the first try and one retry), at most 6 model calls per job.
MAX_ROUNDS = 2
MAX_EXPLAIN_CALLS = 6
HEADING = "About your rights\n"  # the code adds it to a model text; a template already starts with it
SEARCH_BASE = "passenger rights after an airline cancellation: refund, replacement flight, compensation"
RagSource = Literal["ragflow", "file", "none", "error"]


def refund_offer(case: CaseInfo, amounts: CancellationAmounts, held: CaseHolds) -> RefundPayload:
    """The refund of a case. Its compensation follows the alternatives actually held (spec line 66):
    0 if ANY held alternative is exempt, else the band's full amount (0 for notice of 14 days or more).
    The refund is never halved: section 6(b) is about an accepted alternative."""
    refund = (amounts.refund_amount * LEG_FACTOR[case.leg]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    exempt_held = any(option.candidate.exempt for option in held.options)
    compensation = Decimal(0) if exempt_held else amounts.compensation_amount
    return RefundPayload(refund_amount=refund, compensation_amount=compensation)


def search_query(situation: Situation) -> str:
    """The law search of one situation. Fixed words only, chosen by the situation: no personal data."""
    parts = [SEARCH_BASE]
    if situation.leg == "return":
        parts.append("return flight of a round-trip ticket")
    if not situation.has_alternatives:
        parts.append("no replacement flight offered")
    parts.append("compensation owed" if situation.compensation_owed else "no compensation owed, exemption")
    return "; ".join(parts)


def hotel_allows(job: Job, case: CaseInfo, candidate: RankedCandidate) -> bool:
    """False when this flight leaves no hotel night, or its repair expenses are above the cap. A flight-only
    booking has no hotel to check. Judged at the notice time, so a retry gives the same answer."""
    if case.hotel is None:
        return True
    outcome = outcome_for_flight(
        case.hotel, case.leg, candidate.block.scheduled_time, job.flight.scheduled_time, job.notice_at
    )
    return outcome is not None and within_cap(outcome, case.passenger_count)


def hotel_outcomes(job: Job, cases: list[CaseInfo], ranked: dict) -> dict:
    """(case id, flight) -> what that flight does to the hotel, for the cases that have one."""
    outcomes = {}
    for case in cases:
        for candidate in ranked[case.case_id]:
            outcome = hotel_outcome(job, case, candidate)
            if outcome is not None:
                block = candidate.block
                flight = FlightKey(flight_number=block.flight_number, direction=block.direction,
                                   scheduled_time=block.scheduled_time)
                outcomes[(case.case_id, flight)] = outcome
    return outcomes


def alternative_offers(held: CaseHolds) -> list[Offer]:
    return [
        AlternativePayload(
            flight_number=option.candidate.block.flight_number,
            direction=option.candidate.block.direction,
            airport_code=option.candidate.block.airport_code,
            scheduled_time=option.candidate.block.scheduled_time,
            hold_id=option.hold_id,
            compensation_amount=option.candidate.compensation_amount,
            half_compensation=option.candidate.half,
            expires_at=option.expires_at,
        )
        for option in held.options
    ]


def hotel_payload(case: CaseInfo, outcome: HotelOutcome) -> HotelPayload:
    return HotelPayload(
        check_in=outcome.check_in,
        check_out=outcome.check_out,
        late_arrival=outcome.late_arrival,
        cancelled=outcome.cancelled,
        nights_lost=outcome.nights_lost,
        extra_nights=outcome.extra_nights,
        # The traveler gets back what they paid for a night they do not use, also when Issta pays no penalty.
        returned=case.hotel.nightly_price * outcome.nights_lost,
        cost=outcome.cost,
    )


def with_hotel(job: Job, case: CaseInfo, offers: list[Offer], held: CaseHolds) -> list[Offer]:
    """The same offers, each with what it does to the hotel. offers is case_offers(): the held options in
    their order, then the refund. A flight-only booking is left as it is."""
    if case.hotel is None:
        return offers
    outcomes = [hotel_outcome(job, case, option.candidate) for option in held.options]
    outcomes.append(outcome_for_refund(case.hotel, case.leg, job.notice_at))
    return [
        offer.model_copy(update={"hotel": hotel_payload(case, outcome)})
        for offer, outcome in zip(offers, outcomes, strict=True)
    ]


def add_delayed_flight(
    job: Job, choice: AllocationChoice, ranked: dict, block: SeatBlock,
    amounts: dict[int, CancellationAmounts], case_ids: set[int],
) -> tuple[AllocationChoice, dict]:
    """Make the delayed flight one of the 2 options of these cases: their first planned flight stays, and this one
    takes the second place (or the first, when there is no other). It is added AFTER the allocation, so neither
    the model nor the code's plan can leave it out. It goes last in the ranked list: no hold falls back past it."""
    key = FlightKey(flight_number=block.flight_number, direction=block.direction, scheduled_time=block.scheduled_time)
    entries = [
        entry.model_copy(update={"options": entry.options[:1] + [key]}) if entry.case_id in case_ids else entry
        for entry in choice.allocation.cases
    ]
    ranked = {
        case_id: found + rank_candidates(job.flight, [block], amounts[case_id]) if case_id in case_ids else found
        for case_id, found in ranked.items()
    }
    return replace(choice, allocation=Allocation(cases=entries)), ranked


def case_offers(job: Job, case: CaseInfo, amounts: CancellationAmounts, held: CaseHolds) -> list[Offer]:
    """The final offers of a case: its held alternatives, then the refund. ONE place: the posted offers and the
    situation of the explanation are both made from this list, so they can never disagree."""
    refund = refund_offer(case, amounts, held)
    # The delayed flight is not a replacement that can lower the compensation: it owes what the refund owes.
    alternatives = [
        offer.model_copy(update={"compensation_amount": refund.compensation_amount, "half_compensation": False})
        if job.is_delayed_flight(offer) else offer
        for offer in alternative_offers(held)
    ]
    return alternatives + [refund]


def situations_by_case(state: dict) -> dict[int, Situation]:
    """case id -> its Situation, for every OPEN case (the state needs open_cases, amounts and held)."""
    by_id = {c.case_id: c for c in state["open_cases"]}
    return {
        held.case_id: situation_of(
            by_id[held.case_id], case_offers(state["job"], by_id[held.case_id], state["amounts"][held.case_id], held)
        )
        for held in state["held"].cases
    }


class JobState(TypedDict, total=False):
    """What travels between the nodes. total=False: a key exists only after the node that writes it has run.

    Input (written by handle()):  job, now
    split_cases:                  contact_cases, open_cases
    load_plan:                    open_cases (only those still OPEN); with a saved plan also choice, ranked
    compute_amounts:              amounts_known, amounts
    search_blocks:                blocks, delayed_block
    rank:                         ranked
    choose:                       choice (and ranked, when the delayed flight is added)
    save_plan:                    choice, ranked (those of the stored plan)
    hold:                         held
    plan_explanations:            case_situation, situations, passages, rag_source, texts, pending, drafts,
                                  attempt, calls, model_stopped, started_at, llm_errors, accepted, rejected,
                                  reasons, reason_totals, last_reason
    explain:                      attempt, calls, model_stopped, drafts, pending, llm_errors
    guardrail:                    texts, pending, drafts, accepted, rejected, reasons, reason_totals,
                                  last_reason
    finalize_explanations:        explanations
    """

    job: Job
    now: datetime  # read ONCE per job, so every step of one job uses the same moment
    contact_cases: list[CaseInfo]  # sorted by case id
    open_cases: list[CaseInfo]  # sorted by case id
    amounts_known: bool  # False: unknown airport or no amounts for the year (the conditional edge reads it)
    amounts: dict[int, CancellationAmounts]  # case id -> amounts
    blocks: list[SeatBlock]  # the seat blocks near the cancelled flight (one search per job)
    delayed_block: SeatBlock | None  # the flight itself at its new time, when it can be offered
    ranked: dict[int, list[RankedCandidate]]  # case id -> candidates, best first
    choice: AllocationChoice  # the allocation to use, and where it came from (model or fallback)
    held: HoldResult  # the holds really made, every case listed
    # The explanation (7.7). A Situation is hashable, so it is a dict key.
    case_situation: dict[int, Situation]  # case id -> its situation (a case with no entry gets no explanation)
    situations: list[Situation]  # the distinct situations, in case id order
    passages: dict[Situation, list[Passage]]  # only situations that have passages
    rag_source: RagSource  # where the passages came from: ragflow, file, none (no retriever), error
    texts: dict[Situation, str]  # the FINAL model text of each situation the guardrail accepted
    pending: list[Situation]  # situations that still need a model text
    drafts: dict[Situation, Draft]  # the answers of this round, not checked yet
    attempt: int  # rounds done (0, 1, 2)
    calls: int  # model calls for explanations so far
    model_stopped: bool  # True after the first LlmError: no more explanation calls in this job
    started_at: float  # deps.monotonic() when planning started: the time budget counts from here
    llm_errors: int  # this round
    accepted: int  # this round
    rejected: int  # this round
    reasons: dict[str, int]  # this round: guardrail code -> count
    reason_totals: dict[str, int]  # the whole job
    last_reason: dict[Situation, str]  # guardrail code of the last rejected answer: the retry prompt says why
    explanations: dict[int, str]  # case id -> the final text posted with its offers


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
    retriever: LawRetriever | None = None  # None: no law passages, so every case gets the fixed template
    explain_budget_seconds: int = 15  # no new explanation call after this many seconds of the explanation steps
    monotonic: Callable[[], float] = time.monotonic  # a test gives a fake clock


def build_graph(deps: JobGraphDeps):
    """The compiled graph. The nodes are closures over deps: the clients are NOT put in the state."""

    def post(job: Job, case: CaseInfo, offers: list[Offer], explanation: str | None = None) -> None:
        # The request id is the same for every try of the same case, so trips-service logs can be matched.
        post_offers(deps.trips_client, deps.internal_key, case.case_id, offers,
                    f"d{job.disruption_id}-c{case.case_id}", explanation)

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

    def parse_plan(plan: dict) -> SavedPlan:
        # A plan we cannot read fails the job like a failed call: planning again would waste the first holds.
        try:
            return SavedPlan.model_validate_json(json.dumps(plan))
        except ValidationError:
            raise TripsError("the saved plan is not valid") from None

    def from_plan(saved: SavedPlan, cases: list[CaseInfo]) -> JobState:
        choice, ranked = saved.for_cases({c.case_id for c in cases})
        return {"choice": choice, "ranked": ranked}

    def load_plan(state: JobState) -> JobState:
        # The job message has the statuses of the moment of the disruption. On a retry a case may already have
        # its offers, or be closed by the 10 minute rule: no hold and no post for it.
        job = state["job"]
        answer = get_plan(deps.trips_client, deps.internal_key, job.disruption_id, f"d{job.disruption_id}-plan")
        still_open = set(answer.open_case_ids)
        cases = [c for c in state["open_cases"] if c.case_id in still_open]
        if answer.plan is None or not cases:
            return {"open_cases": cases}
        logger.info("plan reused: disruption %s, %s open cases", job.disruption_id, len(cases))
        return {"open_cases": cases, **from_plan(parse_plan(answer.plan), cases)}

    def save_plan_node(state: JobState) -> JobState:
        # Before the first hold. If this fails the job fails here, and nothing is held.
        job, choice = state["job"], state["choice"]
        plan = SavedPlan(allocation=choice.allocation, source=choice.source, reason=choice.reason,
                         ranked=state["ranked"])
        stored = save_plan(deps.trips_client, deps.internal_key, job.disruption_id, plan.model_dump(mode="json"),
                           f"d{job.disruption_id}-plan")
        saved = from_plan(parse_plan(stored), state["open_cases"])
        # The stored plan has no costs. When it is our own allocation, keep our choice: the trace needs its totals.
        if saved["choice"].allocation == choice.allocation:
            saved["choice"] = choice
        return saved

    def compute_amounts(state: JobState) -> JobState:
        # The refund and compensation amounts need the distance tier. If the airport or the year is unknown the
        # amounts are unknown, and the job must not guess: the next node posts empty lists instead.
        job = state["job"]
        delayed = job.type == "DELAY_5H"
        if delayed and job.new_time <= state["now"]:
            # The delayed flight already left (a late delivery): nothing can be offered any more.
            logger.info("delayed flight already left: disruption %s, %s open cases get no offers",
                        job.disruption_id, len(state["open_cases"]))
            return {"amounts_known": False}
        try:
            tier = distance_tier(deps.distances.km(job.flight.airport_code))
            amounts = {
                c.case_id: delay_amounts(c.passenger_count, tier, job.flight.scheduled_time, deps.amounts_table)
                if delayed else
                cancellation_amounts(c.passenger_count, tier, job.notice_at, job.flight.scheduled_time,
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
        job, now = state["job"], state["now"]
        # A delay of 8h or more: its private block, while a hold on it can still be made. None = the job is a
        # plain cancellation.
        delayed = None
        if job.type == "CANCELLED" and job.new_time is not None and job.new_time - now > BEFORE_DELAYED_FLIGHT_MARGIN:
            block = get_seat_block(deps.suppliers_client, job.flight.flight_number, job.flight.direction, job.new_time)
            if block is not None and not block.cancelled:
                delayed = block
        # It is never planned like another flight, also if the search shows it.
        blocks = [b for b in fetch_nearby_blocks(deps.suppliers_client, job.flight, now) if not job.is_delayed_flight(b)]
        return {"blocks": blocks, "delayed_block": delayed}

    def rank(state: JobState) -> JobState:
        # The legal and hotel rules, in code: which flights may be offered to each case, and in what order.
        job, now = state["job"], state["now"]
        ranked = {}
        for c in state["open_cases"]:
            found = rank_candidates(
                job.flight,
                find_candidates(job.flight, c.passenger_count, state["blocks"], now),
                state["amounts"][c.case_id],
            )
            allowed = [candidate for candidate in found if hotel_allows(job, c, candidate)]
            ranked[c.case_id] = sort_by_cost(job, c, allowed)
        return {"ranked": ranked}

    def choose(state: JobState) -> JobState:
        # The AI step. The model only CHOOSES among the candidates the rules approved; choose_allocation checks
        # its answer in code and falls back to allocate() when anything is wrong. build_problem failing is a
        # bug in our data, not a model failure: it leaves the node, as it always did.
        job, cases, ranked, amounts = state["job"], state["open_cases"], state["ranked"], state["amounts"]
        delayed = state["delayed_block"]
        with_delayed = {c.case_id for c in cases if delayed is not None and delayed.free >= c.passenger_count}
        stakes = {
            c.case_id: stake(job, c, ranked[c.case_id], amounts[c.case_id], c.case_id in with_delayed) for c in cases
        }
        problem = build_problem(cases, ranked, stakes)
        try:
            facts = add_costs(facts_from_ranked(ranked), ranked, hotel_outcomes(job, cases, ranked))
        except ValueError:
            # The facts for the prompt cannot be made: that is a failure of the model path, not of the job.
            choice = AllocationChoice(allocation=allocate(problem), source="fallback", reason="prompt_error")
        else:
            bookings = {c.case_id: case_facts(job, c, amounts[c.case_id], c.case_id in with_delayed) for c in cases}
            choice = choose_allocation(problem, facts, deps.llm, bookings)
        # Only the source and the reason code: never the prompt, the answer or a flight.
        logger.info("allocation source=%s reason=%s", choice.source, choice.reason or "none")
        if not with_delayed:
            return {"choice": choice}
        choice, ranked = add_delayed_flight(job, choice, ranked, delayed, amounts, with_delayed)
        return {"choice": choice, "ranked": ranked}

    def hold(state: JobState) -> JobState:
        # Holds are made AFTER the allocation is final. A hold that fails with 409 moves to the case's next
        # candidate (holding.py); a supplier error leaves here and nothing is released (PR 10).
        # Only a delay of under 8h ends every hold before the new time: that traveler still has the delayed flight.
        # A cancellation that carries a new_time keeps today's expiry for the other flights.
        job = state["job"]
        # Read from the job, so a retry with a saved plan gives that flight the same expiry.
        delayed_flight = None
        if job.type == "CANCELLED" and job.new_time is not None:
            delayed_flight = FlightKey(flight_number=job.flight.flight_number, direction=job.flight.direction,
                                       scheduled_time=job.new_time)
        held = hold_allocation(
            state["choice"].allocation, state["open_cases"], state["ranked"],
            partial(hold_seats, deps.suppliers_client), state["now"],
            job.new_time if job.type == "DELAY_5H" else None, delayed_flight,
        )
        return {"held": held}

    def post_offers_node(state: JobState) -> JobState:
        by_id = {c.case_id: c for c in state["open_cases"]}
        explanations = state.get("explanations", {})
        for held in state["held"].cases:  # sorted by case id
            case = by_id[held.case_id]
            offers = case_offers(state["job"], case, state["amounts"][case.case_id], held)
            post(state["job"], case, with_hotel(state["job"], case, offers, held),
                 explanations.get(case.case_id))
        logger.info("job done: disruption %s, %s holds", state["job"].disruption_id,
                    sum(len(h.options) for h in state["held"].cases))
        return {}

    # ---------------------------------------------------------------- the explanation nodes
    def within_limits(state: JobState, calls: int) -> bool:
        # One more model call is allowed: under the cap (2 x situations, at most 6) and inside the time budget.
        cap = min(MAX_ROUNDS * len(state["situations"]), MAX_EXPLAIN_CALLS)
        return calls < cap and deps.monotonic() - state["started_at"] < deps.explain_budget_seconds

    def guarded(node, fallback):
        # An explanation step must never stop post_offers: any error becomes "no more model work, templates".
        def run(state: JobState) -> JobState:
            try:
                return node(state)
            except Exception as exc:  # the log has the class name only: never a text, a passage or a prompt
                logger.warning("explanation step failed: %s", type(exc).__name__)
                return fallback(state)

        return run

    def search_passages(situations: list[Situation]) -> tuple[dict[Situation, list[Passage]], RagSource]:
        # One search per situation. The first error stops the searching: the rest get the template.
        if deps.retriever is None or not situations:
            return {}, "none"
        source: RagSource = "file" if isinstance(deps.retriever, FileRetriever) else "ragflow"
        found: dict[Situation, list[Passage]] = {}
        try:
            for situation in situations:
                passages = deps.retriever.search(search_query(situation), MAX_PASSAGES)
                if passages:
                    found[situation] = passages
        except RagError as exc:
            logger.warning("law search stopped: %s", exc.kind)
            return found, "error"
        except Exception as exc:
            logger.warning("law search failed: unexpected %s", type(exc).__name__)
            return {}, "error"  # an unexpected error: template for everything
        return found, source

    def plan_explanations(state: JobState) -> JobState:
        started = deps.monotonic()
        try:
            # A delay gets no explanation (trips-service writes its fixed rights text): with no situations the
            # explanation nodes search nothing and call no model.
            case_situation = {} if state["job"].type == "DELAY_5H" else situations_by_case(state)
        except Exception as exc:  # a bug here would stop post_offers too; here it only means: no explanation
            logger.warning("explanation planning failed: %s", type(exc).__name__)
            case_situation = {}
        situations = list(dict.fromkeys(case_situation[case_id] for case_id in sorted(case_situation)))
        passages, source = search_passages(situations)
        return {
            "case_situation": case_situation, "situations": situations, "passages": passages, "rag_source": source,
            "texts": {}, "pending": [s for s in situations if s in passages], "drafts": {},
            "attempt": 0, "calls": 0, "model_stopped": False, "started_at": started,
            "llm_errors": 0, "accepted": 0, "rejected": 0, "reasons": {}, "reason_totals": {},
            "last_reason": {},
        }

    def explain(state: JobState) -> JobState:
        # One model call per pending situation. An LlmError is final for its situation AND stops the model for
        # the rest of the job (llm.py already retried a timeout). A situation that is not asked stays pending.
        calls, stopped, drafts, pending, llm_errors = state["calls"], state["model_stopped"], {}, [], 0
        for situation in state["pending"]:
            if stopped or not within_limits(state, calls):
                pending.append(situation)
                continue
            calls += 1
            answer = explain_once(deps.llm, situation, state["passages"][situation],
                                  state["last_reason"].get(situation))
            if isinstance(answer, LlmError):
                llm_errors += 1
                stopped = True
                logger.warning("explanation model call failed: %s", answer.kind)
                continue
            drafts[situation] = answer
            pending.append(situation)
        return {"attempt": state["attempt"] + 1, "calls": calls, "model_stopped": stopped, "drafts": drafts,
                "pending": pending, "llm_errors": llm_errors}

    def guardrail(state: JobState) -> JobState:
        # The code decides: a draft is used only if check_explanation accepts it (its final text has the sections).
        texts, pending, reasons = dict(state["texts"]), [], Counter()
        accepted, last_reason = 0, dict(state["last_reason"])
        for situation in state["pending"]:
            draft = state["drafts"].get(situation)
            if draft is None:
                pending.append(situation)  # not asked (call cap, time budget or a stopped model)
                continue
            result = check_explanation(draft.text, state["passages"][situation], situation)
            if result.ok:
                texts[situation] = result.text
                accepted += 1
            else:
                pending.append(situation)
                reasons[result.code] += 1
                last_reason[situation] = result.code
        totals = Counter(state["reason_totals"]) + reasons
        return {"texts": texts, "pending": pending, "drafts": {}, "accepted": accepted,
                "rejected": sum(reasons.values()), "reasons": dict(reasons), "reason_totals": dict(totals),
                "last_reason": last_reason}

    def finalize_explanations(state: JobState) -> JobState:
        # Every situation without an accepted model text gets the fixed template. A case whose situation is
        # unknown (planning failed) gets no explanation: its offers are posted as before.
        texts = state.get("texts", {})
        explanations = {}
        for case in state["open_cases"]:
            situation = state.get("case_situation", {}).get(case.case_id)
            if situation is not None:
                explanations[case.case_id] = HEADING + texts[situation] if situation in texts else template_text(situation)
        situations = state.get("situations", [])
        totals = state.get("reason_totals", {})
        logger.info("explanations: model=%s template=%s calls=%s rag=%s rejected={%s}",
                    sum(1 for s in situations if s in texts), sum(1 for s in situations if s not in texts),
                    state.get("calls", 0), state.get("rag_source", "none"),
                    ",".join(f"{code}:{totals[code]}" for code in sorted(totals)))
        return {"explanations": explanations}

    # ---------------------------------------------------------------- conditional edges
    def after_plan(state: JobState) -> str:
        return "has_model_work" if state["pending"] else "template_only"

    def after_guardrail(state: JobState) -> str:
        # Retry once: something is still pending, a second round is allowed, the model works, a call is allowed.
        retry = (bool(state["pending"]) and state["attempt"] < MAX_ROUNDS and not state["model_stopped"]
                 and within_limits(state, state["calls"]))
        return "retry" if retry else "done"

    def after_contact(state: JobState) -> str:
        # Where the old handler did "if not open_cases: return": with no OPEN case there is nothing to plan.
        return "has_open" if state["open_cases"] else "none"

    def after_load(state: JobState) -> str:
        return "has_open" if state["open_cases"] else "none"

    def after_amounts(state: JobState) -> str:
        # Where the old handler did "except (UnknownAirport, AmountsNotFound): ...; return".
        if not state["amounts_known"]:
            return "unknown"
        return "saved" if "choice" in state else "known"  # a saved plan: no search, no ranking, no model

    # ---------------------------------------------------------------- wiring
    graph = StateGraph(JobState)

    def add(name: str, node) -> None:
        # Each node goes through the tracer: a span per node. With tracing off this adds the node unchanged.
        graph.add_node(name, deps.tracer.wrap_node(name, node))

    add("split_cases", split_cases)
    add("post_contact", post_contact)
    add("load_plan", load_plan)
    add("compute_amounts", compute_amounts)
    add("post_no_offers", post_no_offers)
    add("search_blocks", search_blocks)
    add("rank", rank)
    add("choose", choose)
    add("save_plan", save_plan_node)
    add("hold", hold)
    add("plan_explanations", plan_explanations)  # these four never raise: see guarded()
    add("explain", guarded(explain, lambda s: {"attempt": s["attempt"] + 1, "model_stopped": True, "drafts": {},
                                               "pending": [], "llm_errors": 0}))
    add("guardrail", guarded(guardrail, lambda s: {"model_stopped": True, "drafts": {}, "pending": [], "accepted": 0,
                                                   "rejected": 0, "reasons": {}}))
    add("finalize_explanations", finalize_explanations)
    add("post_offers", post_offers_node)

    graph.add_edge(START, "split_cases")
    graph.add_edge("split_cases", "post_contact")
    # add_conditional_edges(from, router, {router answer: next node})
    graph.add_conditional_edges("post_contact", after_contact, {"has_open": "load_plan", "none": END})
    graph.add_conditional_edges("load_plan", after_load, {"has_open": "compute_amounts", "none": END})
    graph.add_conditional_edges("compute_amounts", after_amounts, 
                                {"known": "search_blocks", "saved": "hold", "unknown": "post_no_offers"})
    graph.add_edge("post_no_offers", END)
    graph.add_edge("search_blocks", "rank")
    graph.add_edge("rank", "choose")
    graph.add_edge("choose", "save_plan")
    graph.add_edge("save_plan", "hold")
    graph.add_edge("hold", "plan_explanations")
    graph.add_conditional_edges("plan_explanations", after_plan,
                                {"has_model_work": "explain", "template_only": "finalize_explanations"})
    graph.add_edge("explain", "guardrail")
    graph.add_conditional_edges("guardrail", after_guardrail, {"retry": "explain", "done": "finalize_explanations"})
    graph.add_edge("finalize_explanations", "post_offers")
    graph.add_edge("post_offers", END)
    return graph.compile()
