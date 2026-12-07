"""The guardrail (6.3): the model proposes an allocation, the code decides which one is used.

An accepted answer also gets the second choices it left out, by the same rule as allocate().
The model's allocation is used only when every step succeeds, check_allocation reports no violation, it covers
at least as many passengers as allocate(), and with the same number of passengers it does not cost more (hotel
cost plus compensation of the first choices). People come before money. In every other case the deterministic allocate() is used,
and the reason is a fixed code (it never holds the model's text, a flight number or a violation text).

A rejected ANSWER (parse_error, check_failed, worse_coverage, worse_cost) is asked once more, with the same
prompt plus that answer and what was wrong with it (the added text is what makes a second answer different at
temperature 0). The second answer goes through the same checks. A failed CALL is not asked again here: the
client already retries once on a timeout or throttling.
"""

import logging
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Literal, get_args

from app.allocation import (
    Allocation,
    AllocationProblem,
    FlightKey,
    allocate,
    check_allocation,
    covered_passengers,
    fill_second_choices,
)
from app.llm import LlmClient, LlmError
from app.llm_allocation import (
    AllocationParseError,
    CandidateFacts,
    CaseFacts,
    build_prompt,
    parse_allocation,
    retry_prompt,
)

logger = logging.getLogger(__name__)

ReasonCode = Literal[
    "llm_error:timeout",
    "llm_error:access_denied",
    "llm_error:bad_response",
    "llm_error:other",
    "prompt_error",
    "parse_error",
    "check_failed",
    "worse_coverage",
    "worse_cost",
    "no_cases",
    "unexpected",
]
REASON_CODES: tuple[str, ...] = get_args(ReasonCode)  # the fixed codes, in the order above
# One fixed code per LlmError kind. The kind of an LlmError is one of these four words.
LLM_REASON: dict[str, ReasonCode] = {
    "timeout": "llm_error:timeout",
    "access_denied": "llm_error:access_denied",
    "bad_response": "llm_error:bad_response",
    "other": "llm_error:other",
}


@dataclass(frozen=True)
class AllocationChoice:
    allocation: Allocation
    source: Literal["model", "fallback"]
    reason: ReasonCode | None  # None exactly when source is "model"
    attempts: int = 0  # model calls made for this choice: 0, 1 or 2
    # For the trace only. None: not known (no case facts, no usable model answer, or a saved plan).
    fallback_hotel_cost: Decimal | None = None
    fallback_total_cost: Decimal | None = None
    model_hotel_cost: Decimal | None = None
    model_total_cost: Decimal | None = None


def total_costs(
    allocation: Allocation, facts: dict[tuple[int, FlightKey], CandidateFacts], case_facts: dict[int, CaseFacts]
) -> tuple[Decimal, Decimal]:
    """(hotel cost, hotel cost + compensation) over the FIRST choices. A case with none costs "no flight"."""
    hotel = total = Decimal(0)
    for entry in allocation.cases:
        if entry.options:
            fact = facts[(entry.case_id, entry.options[0])]
            hotel += fact.hotel_cost
            total += fact.hotel_cost + fact.compensation
        else:
            hotel += case_facts[entry.case_id].no_flight_hotel_cost
            total += case_facts[entry.case_id].no_flight_cost
    return hotel, total


def _fall_back(fallback: Allocation, reason: ReasonCode, detail: str = "") -> AllocationChoice:
    # The log line holds the reason code only. For "unexpected" the exception class name is added, nothing else.
    logger.warning("allocation fell back: %s%s", reason, f" ({detail})" if detail else "")
    return AllocationChoice(allocation=fallback, source="fallback", reason=reason)


def _judge(
    problem: AllocationProblem,
    facts: dict[tuple[int, FlightKey], CandidateFacts],
    answer: str,
    fallback: Allocation,
    case_facts: dict[int, CaseFacts] | None,
) -> tuple[AllocationChoice, list[str]]:
    """Every check of one answer. Returns the choice and the rule violations (only for check_failed)."""

    def rejected(reason: ReasonCode, violations: list[str] = [], **costs):
        return AllocationChoice(allocation=fallback, source="fallback", reason=reason, **costs), violations

    try:
        proposed = parse_allocation(answer, problem)
    except AllocationParseError:
        return rejected("parse_error")
    violations = check_allocation(problem, proposed)
    if violations:
        return rejected("check_failed", violations)
    costs = {}
    if case_facts is not None:
        costs["model_hotel_cost"], costs["model_total_cost"] = total_costs(proposed, facts, case_facts)
    served, fallback_served = covered_passengers(proposed, problem), covered_passengers(fallback, problem)
    if served < fallback_served:
        return rejected("worse_coverage", **costs)
    if costs and served == fallback_served and costs["model_total_cost"] > total_costs(fallback, facts, case_facts)[1]:
        return rejected("worse_cost", **costs)
    # The holds follow the same order as the fallback's plan.
    turns = {entry.case_id: entry.turn for entry in fallback.cases}
    proposed = Allocation(cases=[e.model_copy(update={"turn": turns[e.case_id]}) for e in proposed.cases])
    # The model may give fewer flights than it could. The code adds the missing second choices (first choices,
    # and so the costs above, are not touched).
    proposed = fill_second_choices(problem, proposed)
    return AllocationChoice(allocation=proposed, source="model", reason=None, **costs), []


def _from_model(
    problem: AllocationProblem,
    facts: dict[tuple[int, FlightKey], CandidateFacts],
    llm: LlmClient,
    fallback: Allocation,
    case_facts: dict[int, CaseFacts] | None,
) -> AllocationChoice:
    """The model path: one question, and one more if the answer is rejected."""
    try:
        prompt = build_prompt(problem, facts, case_facts)
    except ValueError:
        return _fall_back(fallback, "prompt_error")
    question = prompt
    for attempt in (1, 2):
        try:
            answer = llm.complete(question)
        except LlmError as exc:
            return replace(_fall_back(fallback, LLM_REASON[exc.kind]), attempts=attempt)
        choice, violations = _judge(problem, facts, answer, fallback, case_facts)
        choice = replace(choice, attempts=attempt)
        if choice.source == "model":
            return choice
        if attempt == 1:
            logger.info("model answer rejected: %s, asking once more", choice.reason)
            question = retry_prompt(prompt, answer, choice.reason, problem, violations)
    logger.warning("allocation fell back: %s", choice.reason)
    return choice


def choose_allocation(
    problem: AllocationProblem,
    facts: dict[tuple[int, FlightKey], CandidateFacts],
    llm: LlmClient,
    case_facts: dict[int, CaseFacts] | None = None,
) -> AllocationChoice:
    """The allocation to use: the model's when it passes every check, else allocate(problem) with the reason."""
    fallback = allocate(problem)  # pure code: computed first, so every fallback is exactly this
    if not problem.cases:
        return _fall_back(fallback, "no_cases")
    try:
        choice = _from_model(problem, facts, llm, fallback, case_facts)
    except Exception as exc:  # any other error on the model path: the job must not crash
        choice = _fall_back(fallback, "unexpected", type(exc).__name__)
    if case_facts is None or choice.reason == "prompt_error":
        return choice
    hotel, total = total_costs(fallback, facts, case_facts)
    return replace(choice, fallback_hotel_cost=hotel, fallback_total_cost=total)
