"""Langfuse tracing (6.5): one trace per job, a span per graph node, a generation for the model call.

Why we do NOT use the Langfuse callback handler for LangGraph: it sends the WHOLE state as the input of every
node (the job with its booking ids and prices, the seat blocks, ...). Here every span gets a small summary built
from an ALLOW-LIST below: counts, ids of the disruption, the flight (number, direction, airport, time) and a few
fixed words. A new field in the state is never sent by accident, because nothing here reads it.

Never sent: names, emails, tokens, booking ids, prices, URLs, keys, exception text, stack traces.
(The prompt is sent in the generation: it holds only labels F1.., case ids, passenger counts, seats and flags.)

Rules:
  - OFF by default: with no Langfuse settings, get_tracer() gives NULL_TRACER and no Langfuse client is built.
    NULL_TRACER returns the same function and the same model client it is given, so nothing changes.
  - Tracing NEVER breaks a job: every tracing call goes through _quietly(), which logs the class name and goes on.
    An error raised by a node, or by the job, leaves unchanged (the same object).
  - An exception must never pass THROUGH a Langfuse context manager: it would export the message and a stack
    trace (with file paths of this machine). So the wrappers catch it, record the CLASS NAME only, close the
    span with no error, and then re-raise.
  - Sending is done by the SDK in a background thread (batches), so a slow or dead Langfuse never blocks a job.
    shutdown() flushes what is left (called from the lifespan in main.py).
"""

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Protocol

from langfuse import Langfuse, propagate_attributes

from app.config import Settings
from app.explain_guardrail import RULES
from app.jobs import Job
from app.llm import BedrockLlm, FakeLlm, LlmClient, LlmError

logger = logging.getLogger(__name__)

ROOT_NAME = "disruption-job"
GENERATION_NAME = "allocation-model"
TRACE_TAGS = ["cancellation"]  # a CANCELLED job
DELAY_TRACE_TAGS = ["delay"]  # a DELAY_5H job
ANSWER_LIMIT = 4000  # characters of the model's answer kept in the generation
BEDROCK_AFTER_CALL = "after-call.bedrock-runtime.Converse"


def _quietly(what: str, call: Callable[[], Any]) -> Any:
    """Runs a tracing call. If it fails, logs the class name only (never the text) and returns None."""
    try:
        return call()
    except Exception as exc:
        logger.warning("tracing failed (%s): %s", what, type(exc).__name__)
        return None


# ---------------------------------------------------------------------------------------------- allow-lists
def _utc_text(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def summarize_job(job: Job) -> dict:
    """The input of the root span. The flight is not personal data; booking ids and prices are left out."""
    return {
        "disruption_id": job.disruption_id,
        "flight_number": job.flight.flight_number,
        "direction": job.flight.direction,
        "airport_code": job.flight.airport_code,
        "scheduled_time": _utc_text(job.flight.scheduled_time),
        "notice_at": _utc_text(job.notice_at),
        "open_cases": sum(1 for c in job.cases if c.status == "OPEN"),
        "contact_cases": sum(1 for c in job.cases if c.status == "CONTACT"),
        "passengers": sum(c.passenger_count for c in job.cases),
    }


COST_FIELDS = ("fallback_hotel_cost", "model_hotel_cost", "fallback_total_cost", "model_total_cost")


def _costs(choice) -> dict:
    """The totals of the allocation, in NIS, for the whole job. Never a value of one booking."""
    values = {name: getattr(choice, name, None) for name in COST_FIELDS}
    return {name: float(value) for name, value in values.items() if value is not None}


def _cases_with_option(state: dict) -> int:
    return sum(1 for entry in state["choice"].allocation.cases if entry.options)


def _holds(state: dict) -> int:
    return sum(len(entry.options) for entry in state["held"].cases)


# The explanation nodes (7.8): counts and fixed words only. No text, no passage, no query, no case id tied to a text.
# They use .get(): a state without a key gives 0 (a summary must never raise).
RAG_SOURCES = ("ragflow", "file", "none", "error")  # the only words "rag" may have
GUARD_CODES = frozenset(code for code, _ in RULES)  # the only keys "reasons" may have


def _situations_before_planning(state: dict) -> int:
    # The distinct situations of the open cases. Imported here because job_graph imports this module.
    try:
        from app.job_graph import situations_by_case

        return len(set(situations_by_case(state).values()))
    except Exception:  # a missing key or a bad state: a count of 0 is enough for a trace
        return 0


def _count(state: dict, key: str) -> int:
    value = state.get(key)
    return len(value) if value is not None else 0


def _number(state: dict, key: str) -> int:
    value = state.get(key)
    return value if type(value) is int else 0


def _rag_source(state: dict) -> str:
    value = state.get("rag_source")
    return value if value in RAG_SOURCES else "none"


def _reasons(state: dict) -> dict:
    reasons = state.get("reasons") or {}
    return {code: n for code, n in reasons.items() if code in GUARD_CODES and type(n) is int}


def _model_texts(state: dict) -> int:
    texts = state.get("texts") or {}
    return sum(1 for situation in state.get("situations") or [] if situation in texts)


# node name -> function(state) -> small dict. A node that is not listed here is summarized to {}.
_INPUTS: dict[str, Callable[[dict], dict]] = {
    "split_cases": lambda s: {"cases": len(s["job"].cases)},
    "post_contact": lambda s: {"contact": len(s["contact_cases"])},
    "compute_amounts": lambda s: {"open": len(s["open_cases"]), "airport_code": s["job"].flight.airport_code},
    "post_no_offers": lambda s: {"open": len(s["open_cases"])},
    "search_blocks": lambda s: {"open": len(s["open_cases"])},
    "rank": lambda s: {"open": len(s["open_cases"]), "blocks": len(s["blocks"])},
    "choose": lambda s: {"cases": len(s["open_cases"]), "candidates": sum(len(v) for v in s["ranked"].values())},
    "hold": lambda s: {"cases_with_option": _cases_with_option(s)},
    "post_offers": lambda s: {"cases": len(s["held"].cases)},
    "plan_explanations": lambda s: {"cases": _count(s, "open_cases"), "situations": _situations_before_planning(s)},
    "explain": lambda s: {"pending": _count(s, "pending"), "attempt": _number(s, "attempt") + 1},  # the attempt now running
    "guardrail": lambda s: {"drafts": _count(s, "drafts")},
    "finalize_explanations": lambda s: {"pending": _count(s, "pending")},
}
# The output functions get the state AFTER the node (the state plus what the node returned): several nodes
# return nothing and only post, so their numbers come from the state.
_OUTPUTS: dict[str, Callable[[dict], dict]] = {
    "split_cases": lambda s: {"open": len(s["open_cases"]), "contact": len(s["contact_cases"])},
    "post_contact": lambda s: {"posted": len(s["contact_cases"])},
    "compute_amounts": lambda s: {"amounts_known": bool(s["amounts_known"])},
    "post_no_offers": lambda s: {"posted": len(s["open_cases"])},
    "search_blocks": lambda s: {"blocks": len(s["blocks"])},
    "rank": lambda s: {"candidates_per_case": {str(case_id): len(found) for case_id, found in s["ranked"].items()}},
    "choose": lambda s: {
        "source": s["choice"].source,
        "reason": s["choice"].reason or "none",
        "attempts": s["choice"].attempts,
        "cases_with_option": _cases_with_option(s),
        **_costs(s["choice"]),
    },
    "hold": lambda s: {
        "holds": _holds(s),
        "cases_without_option": sum(1 for entry in s["held"].cases if not entry.options),
    },
    # one refund offer per case, plus the held alternatives
    "post_offers": lambda s: {"posted": len(s["held"].cases), "offers_total": _holds(s) + len(s["held"].cases)},
    "plan_explanations": lambda s: {"with_passages": _count(s, "passages"), "rag": _rag_source(s)},
    "explain": lambda s: {"drafted": _count(s, "drafts"), "llm_errors": _number(s, "llm_errors")},
    "guardrail": lambda s: {"accepted": _number(s, "accepted"), "rejected": _number(s, "rejected"), "reasons": _reasons(s)},
    "finalize_explanations": lambda s: {"model": _model_texts(s), "template": _count(s, "situations") - _model_texts(s)},
}


def summarize_node_input(name: str, state: dict) -> dict:
    summarize = _INPUTS.get(name)
    return summarize(state) if summarize else {}


def summarize_node_output(name: str, state: dict) -> dict:
    summarize = _OUTPUTS.get(name)
    return summarize(state) if summarize else {}


# ---------------------------------------------------------------------------------------------- the tracer
class JobRun(Protocol):
    def finish(self, final_state: dict) -> None: ...


class Tracer(Protocol):
    def wrap_node(self, name: str, fn: Callable[[dict], dict]) -> Callable[[dict], dict]: ...
    def wrap_llm(self, llm: LlmClient) -> LlmClient: ...
    def job_run(self, job: Job) -> Any: ...  # a context manager that gives a JobRun
    def shutdown(self) -> None: ...


class _NullRun:
    def finish(self, final_state: dict) -> None:
        pass


class NullTracer:
    """Tracing is off. Everything it is given comes back unchanged."""

    def wrap_node(self, name, fn):
        return fn

    def wrap_llm(self, llm):
        return llm

    @contextmanager
    def job_run(self, job: Job) -> Iterator[JobRun]:
        yield _NullRun()

    def shutdown(self) -> None:
        pass


NULL_TRACER = NullTracer()


class _Run:
    """The root span of one job. finish() adds the allocation source and reason once the graph has ended."""

    def __init__(self, root):
        self._root = root

    def finish(self, final_state: dict) -> None:
        def record():
            choice = final_state.get("choice")
            source = choice.source if choice is not None else "none"
            reason = (choice.reason or "none") if choice is not None else "none"
            held = final_state.get("held")
            holds = sum(len(entry.options) for entry in held.cases) if held is not None else 0
            # Langfuse (5.3.0) cannot change the TRACE metadata after the trace has started, so the source and
            # the reason go on the root span's metadata and output.
            self._root.update(
                output={"allocation_source": source, "allocation_reason": reason, "holds": holds, **_costs(choice)},
                metadata={"allocation_source": source, "allocation_reason": reason},
            )

        _quietly("finish job", record)


class LangfuseTracer:
    def __init__(self, client: Langfuse):
        self._client = client

    def _open(self, what: str, make_arguments: Callable[[], dict]):
        """Starts an observation and makes it the current one. Returns (context manager, observation) or None."""

        def start():
            manager = self._client.start_as_current_observation(**make_arguments())
            return manager, manager.__enter__()

        return _quietly(what, start)

    @staticmethod
    def _close(manager) -> None:
        # No exception is passed in: an exception would be exported with its text and stack trace.
        _quietly("close span", lambda: manager.__exit__(None, None, None))

    def wrap_node(self, name: str, fn: Callable[[dict], dict]) -> Callable[[dict], dict]:
        def traced_node(state: dict) -> dict:
            opened = self._open(
                "start node span",
                lambda: {"name": name, "as_type": "span", "input": summarize_node_input(name, state)},
            )
            if opened is None:
                return fn(state)  # tracing is broken: the node still runs
            manager, span = opened
            try:
                result = fn(state)
            except BaseException as exc:
                _quietly("mark node error", lambda: span.update(level="ERROR", status_message=type(exc).__name__))
                raise
            else:
                _quietly("node output", lambda: span.update(output=summarize_node_output(name, {**state, **result})))
                return result
            finally:
                self._close(manager)

        return traced_node

    def wrap_llm(self, llm: LlmClient) -> LlmClient:
        return TracedLlm(llm, self._client)

    @contextmanager
    def job_run(self, job: Job) -> Iterator[JobRun]:
        opened = self._open_root(job)
        if opened is None:
            yield _NullRun()
            return
        managers, root = opened
        try:
            yield _Run(root)
        except BaseException as exc:
            _quietly("mark job error", lambda: root.update(level="ERROR", status_message=type(exc).__name__))
            raise
        finally:
            for manager in reversed(managers):
                self._close(manager)

    def _open_root(self, job: Job):
        """The trace attributes and the root span. Returns ([managers to close], root span) or None."""
        managers = []

        def start():
            # The session groups the traces of one disruption, so a job delivered twice shows as two traces
            # of the same session. These attributes are fixed when the trace starts.
            attributes = propagate_attributes(
                session_id=f"disruption-{job.disruption_id}",
                trace_name=ROOT_NAME,
                tags=DELAY_TRACE_TAGS if job.type == "DELAY_5H" else TRACE_TAGS,
                metadata={"disruption_id": str(job.disruption_id), "job_version": str(job.version)},
            )
            attributes.__enter__()
            managers.append(attributes)
            root_manager = self._client.start_as_current_observation(
                name=ROOT_NAME, as_type="span", input=summarize_job(job)
            )
            root = root_manager.__enter__()
            managers.append(root_manager)
            return root

        root = _quietly("start job span", start)
        if root is None:
            for manager in reversed(managers):  # close what was opened before the failure
                self._close(manager)
            return None
        return managers, root

    def shutdown(self) -> None:
        _quietly("shutdown", lambda: self._client.shutdown())


class TracedLlm:
    """Wraps a model client: each complete() is one generation (model, prompt, answer, latency, tokens)."""

    def __init__(self, inner: LlmClient, client: Langfuse):
        self.inner = inner
        self._client = client
        if isinstance(inner, BedrockLlm):
            self._model, self._mode = inner.model_id, "bedrock"
            # The Converse answer has the token counts, but BedrockLlm returns only the text. This hook sees the
            # parsed answer of every try, inside the same thread and the same generation, and adds the counts.
            _quietly("usage hook", lambda: inner.client.meta.events.register(BEDROCK_AFTER_CALL, self._on_after_call))
        else:
            self._model, self._mode = ("fake", "fake") if isinstance(inner, FakeLlm) else ("unknown", "other")

    def _on_after_call(self, parsed, **kwargs) -> None:
        def record():
            usage = parsed.get("usage") if isinstance(parsed, dict) else None
            if not isinstance(usage, dict):
                return
            tokens_in, tokens_out = usage.get("inputTokens"), usage.get("outputTokens")
            if not all(type(n) is int and n >= 0 for n in (tokens_in, tokens_out)):  # type() is int: not a bool
                return
            total = usage.get("totalTokens")
            if type(total) is not int or total < 0:
                total = tokens_in + tokens_out
            self._client.update_current_generation(
                usage_details={"input": tokens_in, "output": tokens_out, "total": total}
            )

        _quietly("token usage", record)

    def complete(self, prompt: str) -> str:
        opened = self._open_generation(prompt)
        if opened is None:
            return self.inner.complete(prompt)
        manager, generation = opened
        try:
            answer = self.inner.complete(prompt)
        except BaseException as exc:
            # LlmError text is the kind and at most an AWS error code (llm.py). Any other error: class name only.
            message = str(exc) if isinstance(exc, LlmError) else type(exc).__name__
            _quietly("mark model error", lambda: generation.update(level="ERROR", status_message=message))
            raise
        else:
            _quietly("model output", lambda: generation.update(output=answer[:ANSWER_LIMIT]))
            return answer
        finally:
            LangfuseTracer._close(manager)

    def _open_generation(self, prompt: str):
        def start():
            manager = self._client.start_as_current_observation(
                name=GENERATION_NAME,
                as_type="generation",
                model=self._model,
                input=prompt,
                metadata={"mode": self._mode},
            )
            return manager, manager.__enter__()

        return _quietly("start generation", start)


def get_tracer(settings: Settings) -> Tracer:
    """NULL_TRACER unless all the Langfuse settings are set. The values are passed explicitly: the SDK would
    otherwise read os.environ itself. A client that cannot be built means no tracing, not a failed start."""
    if not settings.langfuse_enabled:
        return NULL_TRACER
    try:
        client = Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key.get_secret_value(),
            base_url=settings.langfuse_host,
            environment=settings.langfuse_environment,
        )
    except Exception as exc:
        logger.warning("tracing is off: the Langfuse client could not be built (%s)", type(exc).__name__)
        return NULL_TRACER
    return LangfuseTracer(client)
