"""The guardrail (6.3): the model proposes an allocation, the code decides which one is used.

The model's allocation is used only when every step succeeds, check_allocation reports no violation, and it
covers at least as many passengers as allocate(). In every other case the deterministic allocate() is used,
and the reason is a fixed code (it never holds the model's text, a flight number or a violation text).

The model is not asked again after a bad answer: the client already retries once on a timeout or throttling,
and with temperature 0 a second ask of the same prompt gives the same answer.
"""

import logging
from dataclasses import dataclass
from typing import Literal, get_args

from app.allocation import Allocation, AllocationProblem, FlightKey, allocate, check_allocation
from app.llm import LlmClient, LlmError
from app.llm_allocation import AllocationParseError, CandidateFacts, build_prompt, parse_allocation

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


def covered_passengers(allocation: Allocation, problem: AllocationProblem) -> int:
    """The passengers of the cases that have at least one option: what the allocation actually serves."""
    passengers = {case.case_id: case.passenger_count for case in problem.cases}
    return sum(passengers[entry.case_id] for entry in allocation.cases if entry.options)


def _fall_back(fallback: Allocation, reason: ReasonCode, detail: str = "") -> AllocationChoice:
    # The log line holds the reason code only. For "unexpected" the exception class name is added, nothing else.
    logger.warning("allocation fell back: %s%s", reason, f" ({detail})" if detail else "")
    return AllocationChoice(allocation=fallback, source="fallback", reason=reason)


def _from_model(
    problem: AllocationProblem,
    facts: dict[tuple[int, FlightKey], CandidateFacts],
    llm: LlmClient,
    fallback: Allocation,
) -> AllocationChoice:
    """The model path. Every failure it can name returns the fallback with its code."""
    try:
        prompt = build_prompt(problem, facts)
    except ValueError:
        return _fall_back(fallback, "prompt_error")
    try:
        answer = llm.complete(prompt)
    except LlmError as exc:
        return _fall_back(fallback, LLM_REASON[exc.kind])
    try:
        proposed = parse_allocation(answer, problem)
    except AllocationParseError:
        return _fall_back(fallback, "parse_error")
    if check_allocation(problem, proposed):
        return _fall_back(fallback, "check_failed")
    if covered_passengers(proposed, problem) < covered_passengers(fallback, problem):
        return _fall_back(fallback, "worse_coverage")
    return AllocationChoice(allocation=proposed, source="model", reason=None)


def choose_allocation(
    problem: AllocationProblem,
    facts: dict[tuple[int, FlightKey], CandidateFacts],
    llm: LlmClient,
) -> AllocationChoice:
    """The allocation to use: the model's when it passes every check, else allocate(problem) with the reason."""
    fallback = allocate(problem)  # pure code: computed first, so every fallback is exactly this
    if not problem.cases:
        return _fall_back(fallback, "no_cases")
    try:
        return _from_model(problem, facts, llm, fallback)
    except Exception as exc:  # any other error on the model path: the job must not crash
        return _fall_back(fallback, "unexpected", type(exc).__name__)
