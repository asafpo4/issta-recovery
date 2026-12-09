"""Sends the eval scores to Langfuse (18.4), only behind the --langfuse flag of `python -m app.evals`.

One TRACE per scenario run, and one SCORE per number on that trace. The Langfuse calls (SDK 5.3.0, as in
app/tracing.py):
  propagate_attributes(session_id, trace_name, tags, metadata)   the trace-level fields, set before the root span
  client.start_as_current_observation(name, as_type="span", input)   the root span of the trace; span.trace_id
  client.create_score(trace_id, name, value, data_type="NUMERIC", environment)   one number on that trace

THE TWO MODES CANNOT BE CONFUSED: "offline" (the model is the scripted FakeLlm) and "real" (the real model) differ in
the Langfuse ENVIRONMENT (eval-offline / eval-real), the trace name, the second tag and the session id. Every trace
also has the tag "eval", so all eval traces filter apart from the traces of real jobs.

PRIVACY, BY CONSTRUCTION: this file never copies a result as it is. What may be sent is listed here and nowhere else:
  - the trace input and metadata: the scenario name (a letter and a number, checked), the question (Q1 or Q2),
    the mode and the repeat number;
  - the trace output: fixed words from a fixed vocabulary (the allocation source, the fallback reason code, the
    guardrail code) and counts;
  - the scores: only the names in SCORE_NAMES, only numbers.
Never sent: a prompt, a model answer or text, a flight, a case id, a failure or warning text, a comment, a key.
Anything else in a result is ignored, and a value that is not in the vocabulary is dropped.
"""

import logging
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from langfuse import Langfuse, propagate_attributes

from app.allocation_choice import REASON_CODES
from app.explain_guardrail import RULES

logger = logging.getLogger(__name__)

MODES = ("offline", "real")
QUESTIONS = ("Q1", "Q2")
SCENARIO_NAME = re.compile(r"[AE][0-9]{1,2}")  # A2, A12, E1: the names of our scenarios
# Langfuse cannot store infinity. The only infinite score is a cost ratio: the fallback costs nothing and the choice
# does. It is sent as +10 (or -10): far above the threshold "at most 1", so it still reads as a failure.
INFINITY_CAP = 10.0
# The only scores that may be sent, in the order they are sent.
SCORE_NAMES = (
    "valid", "violations", "coverage_vs_fallback", "coverage_vs_optimal", "priority_inversions",
    "priority_inversions_unexcused", "first_before_second", "cost_vs_fallback", "stable",
    "final_correct", "from_model", "retrieval_complete", "template_correct",
)
SOURCES = ("model", "fallback")
# The words of the trace output: the fallback reasons of allocation_choice.py, the codes of the explanation guardrail,
# and the model error kinds of the explanation. Nothing else is ever sent as a word.
REASONS = frozenset(REASON_CODES)
GUARD_CODES = frozenset(code for code, _ in RULES) | {f"llm_error:{kind}" for kind in
                                                      ("timeout", "access_denied", "bad_response", "other")}


def environment_of(mode: str) -> str:
    """The Langfuse environment of a mode. Raises ValueError for another mode."""
    if mode not in MODES:
        raise ValueError("mode must be offline or real")
    return f"eval-{mode}"


def score_value(value) -> float | None:
    """A score as a number for Langfuse, or None (skip it). Booleans and 0/1 become 1.0 and 0.0; infinity is capped
    (INFINITY_CAP); None, NaN and anything that is not a number are skipped, never sent as text."""
    if isinstance(value, bool):
        return float(value)
    if not isinstance(value, (int, float)) or math.isnan(value):
        return None
    if math.isinf(value):
        return math.copysign(INFINITY_CAP, value)
    return float(value)


def safe_scores(result) -> dict[str, float]:
    """The allow-listed scores of a result, as numbers. A name that is not in SCORE_NAMES is dropped."""
    found = {}
    for name in SCORE_NAMES:
        value = score_value(result.scores.get(name))
        if value is not None:
            found[name] = value
    return found


def _word(value, vocabulary) -> str | None:
    """A fixed word: the value if it is in the vocabulary, "none" for None, else None (dropped)."""
    if value is None:
        return "none"
    return value if isinstance(value, str) and value in vocabulary else None


def _small_int(value, allowed) -> int | None:
    # bool is an int in Python: True would pass for 1, so it is turned into a number first, on purpose.
    value = int(value) if isinstance(value, bool) else value
    return value if type(value) is int and value in allowed else None


def safe_output(result) -> dict:
    """The trace output: fixed words and counts from result.details, and nothing else."""
    details, out = result.details, {}
    if details.get("source") in SOURCES:
        out["source"] = details["source"]
    if "reason" in details and (word := _word(details["reason"], REASONS)) is not None:
        out["reason"] = word
    if (attempts := _small_int(details.get("attempts"), range(0, 3))) is not None:
        out["attempts"] = attempts
    if (from_model := _small_int(details.get("from_model"), (0, 1))) is not None:
        out["from_model"] = from_model
    if (first_try := _small_int(details.get("first_try"), (0, 1))) is not None:
        out["first_try"] = first_try
    if "first_code" in details and (word := _word(details["first_code"], GUARD_CODES)) is not None:
        out["first_code"] = word
    if isinstance(details.get("problems"), list):
        out["problems"] = len(details["problems"])  # a count: the texts of the problems stay here
    return out


@dataclass
class SendSummary:
    attempted: int
    traces: int = 0  # traces sent whole
    scores: int = 0  # scores sent
    errors: list[str] = field(default_factory=list)  # the class name of every failure, one per trace


def make_client(settings, mode: str) -> Langfuse:
    """The Langfuse client of a mode. The values are passed explicitly (the SDK would otherwise read os.environ), and
    the environment is the mode's. Nothing is sent until a trace is made. Raises ValueError for another mode."""
    return Langfuse(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key.get_secret_value(),
        base_url=settings.langfuse_host,
        environment=environment_of(mode),
    )


def _send_one(client, result, mode: str, repeat: int, run_id: str) -> int:
    """One trace and its scores. Returns the number of scores sent. Raises ValueError for a name or a question
    that is not one of ours (nothing is sent then), or any error of the client."""
    if not SCENARIO_NAME.fullmatch(result.name) or result.question not in QUESTIONS:
        raise ValueError("a scenario name or a question that is not one of ours")
    fields = {"scenario": result.name, "question": result.question, "mode": mode, "repeat": repeat}
    scores, failed = safe_scores(result), None
    with propagate_attributes(
        session_id=f"eval-{mode}-{run_id}",
        trace_name=f"eval-{mode}",
        # The environment follows the MODE, not the client: results of the real mode sent through a client made for
        # offline (or the other way) still land in their own environment.
        environment=environment_of(mode),
        tags=["eval", mode],
        metadata={key: str(value) for key, value in fields.items()},  # Langfuse metadata values are text
    ):
        with client.start_as_current_observation(name=f"eval-{result.name}", as_type="span", input=fields) as root:
            # An exception must not pass THROUGH the Langfuse context manager (it would export its text): it is
            # kept, the span is closed, and it is raised after.
            try:
                root.update(output=safe_output(result))
                trace_id = root.trace_id
            except Exception as exc:
                failed = exc
    if failed is not None:
        raise failed
    for name, value in scores.items():
        client.create_score(trace_id=trace_id, name=name, value=value, data_type="NUMERIC",
                            environment=environment_of(mode))
    return len(scores)


def send_results(client, results: list, mode: str, repeat: int = 1, run_id: str | None = None) -> SendSummary:
    """One trace per result, with its scores. A failure of one trace is counted by class name only, and the next
    traces are still sent. Raises ValueError (before anything is sent) for an unknown mode or a repeat below 1."""
    environment_of(mode)
    if repeat < 1:
        raise ValueError("repeat starts at 1")
    run_id = run_id or datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    summary = SendSummary(attempted=len(results))
    for result in results:
        try:
            summary.scores += _send_one(client, result, mode, repeat, run_id)
            summary.traces += 1
        except Exception as exc:  # the class name only: its text could hold a URL
            summary.errors.append(type(exc).__name__)
            logger.warning("eval scores: a trace was not sent (%s)", type(exc).__name__)
    return summary
