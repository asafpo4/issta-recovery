"""The real-model run of the evals (18.8b): `python -m app.evals --real [--langfuse] [--runs N] [--max-calls N]`.

The same scenarios as the offline run, but the model answers come from the REAL model, through the same client the
service uses (app/llm.py get_llm_client, with the model id and the profile of the settings). The law passages come from
the local file (FileRetriever): no RAGFlow, no second service. Only YOU run it: it prints a plan and waits for "yes".

What it reports (nothing is PASS or FAIL against the scripted expectations: a real model has no script):
  Q1  per scenario and in total: answers accepted, fallbacks and each reason, the average coverage_vs_fallback and
      cost_vs_fallback, and how often the model was strictly cheaper;
  Q2  per scenario and in total: guard_first_pass, model_correct, final_correct_rate, model_used_rate
      (the functions of scoring_explanation.py).
What is HARD (exit 1, the scenario and the run are named): valid, first_before_second, stable (Q1) and final_correct,
template_correct (Q2), on the FINAL result of a run. A miss there is a bug in our code, not a weak model.
priority_inversions_unexcused is only REPORTED here: the guardrail does not check the order of the stakes, so a real
model can pass it and still invert a priority. That is a finding about fairness, not a bug.

Safety locks:
  1. a hard cap on model calls (CountingLlm). It counts every request to the model, also a retry the client makes on
     a timeout, and stops the run when the cap is reached. A scenario that was cut by the cap is dropped, not half counted;
     the report says so and lists what was not run;
  2. the plan (scenarios, runs, maximum calls, estimated maximum cost) is printed first, and nothing is called unless a
     person types yes. No terminal, or any other answer: nothing is called, exit 2;
  3. the model id comes from the settings (BEDROCK_MODEL_ID), never from this file. LLM_MODE must be bedrock.

Privacy: the report and Langfuse hold scenario names, counts and fixed codes only. Never a prompt, a model text, a
key or an account number. The one exception is the opt-in --show-text (18.8d): it prints the final model text of a
wrong Q2 run in the terminal, and nowhere else. A failure prints the class name only.

Exit codes: 0 done (also when stopped by the cap), 1 a hard threshold failed in a run, 2 nothing was called (wrong
command line, settings, no yes), 3 the scores could not be sent to Langfuse.
"""

import math
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal

from app.config import load_settings
from app.evals import runner
from app.evals.langfuse_scores import environment_of, send_results
from app.evals.runner import ScenarioResult, play_allocation, play_explanation
from app.evals.scenarios import SCENARIOS, AllocationScenario, scenario_by_name
from app.evals.scoring_explanation import (
    ExplanationRun,
    final_correct_rate,
    guard_first_pass,
    model_correct,
    model_used_rate,
)
from app.law import Situation
from app.llm import MAX_TOKENS, FakeLlm, get_llm_client

MODE = "real"
DEFAULT_RUNS = 4  # the plan: one dry run and three repeats
MAX_RUNS = 10
DEFAULT_MAX_CALLS = 150  # the plan: 136 at most for 17 scenarios x 4 runs
MAX_MAX_CALLS = 1000
CALLS_PER_SCENARIO = 2  # an answer, and one more when it is rejected (MAX_ROUNDS of the job graph, 2 attempts of the allocation)

# The scenarios where a real model answer means something: the 9 allocation problems and the 8 explanation situations
# of the plan (17). The inputs are the same as offline. A3 and A5 stay in: their INPUT is a trap for a real model
# (a high stake against more people, a second choice that takes the last seat); only their scripted answer is offline.
REAL_NAMES = ("A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8", "A11",
              "E1", "E2", "E3", "E4", "E5", "E6", "E7", "E8")
LEFT_OUT = {
    "A9": "its input is one seat and two equal cases (A4 again): the overbooking is only in the scripted answer",
    "A10": "its point is a scripted answer that is valid but serves fewer people (the plan leaves it out)",
    "A12": "its point is a scripted timeout: a real call is not made to time out",
    "E9": "its point is a scripted first text that the guardrail rejects: a real model writes its own text",
    "E10": "its point is two scripted texts that the guardrail rejects: a real model writes its own texts",
    "E11": "its point is a scripted first text that leaves out a section: a real model writes its own texts",
}

# ---- THE PRICE: NOT CONFIRMED. -------------------------------------------------------------------------------------
# Looked up on 2026-12-09. The official page https://aws.amazon.com/bedrock/pricing/ was fetched: its Amazon Nova section
# has headings only, no Nova Pro prices (the tables are not in the text that was fetched). The figures below are those of
# AWS blog posts (aws.amazon.com/blogs/machine-learning/), which quote Nova Pro at 0.0008 USD per 1,000 input tokens and
# 0.0032 USD per 1,000 output tokens for US East (Ohio), in posts more than a year old. The Bedrock regional-availability
# page also lists Nova Pro in us-east-1 as "Legacy" with an end of life on 2026-09-30. Check the pricing page and the model
# lifecycle page yourself before you trust the estimate. Set PRICE_CONFIRMED to True only after that.
PRICE_PER_1K_INPUT = Decimal("0.0008")
PRICE_PER_1K_OUTPUT = Decimal("0.0032")
PRICE_CONFIRMED = False
CHARS_PER_TOKEN = 3  # a cautious guess for English and JSON (4 would be the usual): it makes the maximum higher
PRICE_NOTE = ("price NOT CONFIRMED: the figures come from older AWS blog posts, not from the pricing page; "
              "check it before you trust this number")


class UsageError(Exception):
    """The command line is wrong."""


class CapReached(Exception):
    """The cap on model calls was reached: the call was NOT made."""


@dataclass(frozen=True)
class Options:
    runs: int
    max_calls: int
    langfuse: bool
    show_text: bool = False


def _whole_number(text: str, low: int, high: int) -> int:
    if not (text.isascii() and text.isdigit()) or not low <= int(text) <= high:
        raise UsageError
    return int(text)


def parse_args(argv: list[str]) -> Options:
    """The options of --real. Raises UsageError for anything else (nothing runs then)."""
    if "--real" not in argv:
        raise UsageError
    seen: set[str] = set()
    runs, max_calls, langfuse, show_text = DEFAULT_RUNS, DEFAULT_MAX_CALLS, False, False
    i = 0
    while i < len(argv):
        flag = argv[i]
        if flag in seen or flag not in ("--real", "--langfuse", "--show-text", "--runs", "--max-calls"):
            raise UsageError
        seen.add(flag)
        if flag == "--langfuse":
            langfuse = True
        elif flag == "--show-text":
            show_text = True
        elif flag in ("--runs", "--max-calls"):
            i += 1
            if i >= len(argv):
                raise UsageError
            if flag == "--runs":
                runs = _whole_number(argv[i], 1, MAX_RUNS)
            else:
                max_calls = _whole_number(argv[i], 1, MAX_MAX_CALLS)
        i += 1
    return Options(runs, max_calls, langfuse, show_text)


# ------------------------------------------------------------------------------------------------ the cap
class _CountedClient:
    """Stands in front of the boto3 client of the service's BedrockLlm: every request is counted first, a retry of
    the client too. Anything else is passed through."""

    def __init__(self, client, counter: "CountingLlm"):
        self._client, self._counter = client, counter

    def converse(self, **kwargs):
        self._counter.take()
        return self._client.converse(**kwargs)

    def __getattr__(self, name):
        return getattr(self._client, name)


class CountingLlm:
    """Counts the calls to the model and refuses the one after the cap. It is put around the client of the service;
    it is not a second client. With the real client the count is per request (a retry inside the client counts);
    with any other client (a test) it is per complete()."""

    def __init__(self, inner, cap: int):
        self.inner, self.cap, self.calls, self.hit_cap = inner, cap, 0, False
        self._by_request = False
        client = getattr(inner, "client", None)
        if client is not None and hasattr(client, "converse"):
            inner.client = _CountedClient(client, self)
            self._by_request = True

    def take(self) -> None:
        if self.calls >= self.cap:
            self.hit_cap = True
            raise CapReached
        self.calls += 1

    def complete(self, prompt: str) -> str:
        if not self._by_request:
            self.take()
        return self.inner.complete(prompt)


# ------------------------------------------------------------------------------------------------ the plan
@dataclass(frozen=True)
class Plan:
    names: tuple[str, ...]
    left_out: tuple[str, ...]
    runs: int
    calls_per_run: int
    max_calls: int
    cap: int
    max_cost: Decimal
    model_id: str


def _prompt_chars(scenario) -> int:
    """The characters of the first prompt and of its retry prompt, as the real code builds them. A model that only
    says "no" is rejected by every check, so the code asks twice. Offline: nothing is called."""
    llm = FakeLlm("no")
    if isinstance(scenario, AllocationScenario):
        play_allocation(scenario, llm)
    else:
        play_explanation(Situation(*scenario.situation), llm)
    return sum(len(prompt) for prompt in llm.prompts)


def estimate_max_cost(names: tuple[str, ...], runs: int) -> Decimal:
    """The most the run can cost at the prices above: the input of both prompts of a scenario, and the largest answer
    the client allows (MAX_TOKENS) for both calls. Real answers are much shorter, so this is far above the usual cost."""
    total = Decimal(0)
    for name in names:
        chars = _prompt_chars(scenario_by_name(name))
        tokens_in = Decimal(math.ceil(chars / CHARS_PER_TOKEN))
        total += tokens_in * PRICE_PER_1K_INPUT / 1000
        total += Decimal(CALLS_PER_SCENARIO * MAX_TOKENS) * PRICE_PER_1K_OUTPUT / 1000
    return total * runs


def build_plan(names: tuple[str, ...], runs: int, cap: int, model_id: str) -> Plan:
    calls_per_run = CALLS_PER_SCENARIO * len(names)
    left_out = tuple(s.name for s in SCENARIOS if s.name not in names)
    return Plan(names, left_out, runs, calls_per_run, calls_per_run * runs, cap,
                estimate_max_cost(names, runs), model_id)


def plan_lines(plan: Plan) -> list[str]:
    note = "" if PRICE_CONFIRMED else f" ({PRICE_NOTE})"
    lines = [
        "REAL-MODEL EVAL RUN. Nothing has been called yet.",
        f"Model: {plan.model_id} (from the settings)",
        f"Scenarios ({len(plan.names)}): {' '.join(plan.names)}",
        f"Left out ({len(plan.left_out)}): {' '.join(plan.left_out)}",
    ]
    lines += [f"  {name}: {LEFT_OUT.get(name, 'not chosen')}" for name in plan.left_out]
    lines += [
        f"Runs per scenario: {plan.runs}",
        f"Maximum model calls: {plan.max_calls} ({len(plan.names)} scenarios x {CALLS_PER_SCENARIO} calls x {plan.runs} runs)",
        f"Hard cap: {plan.cap} calls (every request counts, a retry of the client too)",
        f"Estimated maximum cost: about ${plan.max_cost:.2f}{note}",
    ]
    if plan.cap < plan.max_calls:
        lines.append(f"The cap is below the maximum: the run will stop at call {plan.cap} and leave the rest out.")
    return lines


# ------------------------------------------------------------------------------------------------ hard thresholds
def real_failures(question: str, scores: dict) -> list[str]:
    """The hard thresholds that a FINAL result missed, as 'name=value'. See the top of this file."""
    wanted = ({"valid": 1, "first_before_second": 0, "stable": 1} if question == "Q1"
              else {"final_correct": 1, "template_correct": 1})
    return [f"{name}={scores.get(name)}" for name, good in wanted.items() if scores.get(name) != good]


# ------------------------------------------------------------------------------------------------ the run
@dataclass
class Outcome:
    run: int
    result: ScenarioResult
    explanation: ExplanationRun | None  # Q2 only; the final text stays in memory, it is never printed


@dataclass
class Finished:
    outcomes: list[Outcome] = field(default_factory=list)
    not_run: list[tuple[int, str]] = field(default_factory=list)  # (run, scenario name)


def run_scenarios(names: tuple[str, ...], runs: int, counter: CountingLlm) -> Finished:
    finished = Finished()
    for run in range(1, runs + 1):
        for name in names:
            if counter.hit_cap:
                finished.not_run.append((run, name))
                continue
            scenario = scenario_by_name(name)
            explanation, failures = None, []
            try:
                if isinstance(scenario, AllocationScenario):
                    scores, details = play_allocation(scenario, counter)
                else:
                    scores, details, explanation = play_explanation(Situation(*scenario.situation), counter)
            except Exception as exc:  # the class name only
                if counter.hit_cap:
                    finished.not_run.append((run, name))
                    continue
                scores, details, failures = {}, {}, [f"run error ({type(exc).__name__})"]
            if counter.hit_cap:  # the cap came during this scenario: its result is dropped, not half counted
                finished.not_run.append((run, name))
                continue
            result = ScenarioResult(name, scenario.question, scores, details)
            result.failures = failures or real_failures(scenario.question, scores)
            if failures == [] and scenario.question == "Q1" and scores.get("priority_inversions_unexcused"):
                result.warnings.append(f"priority_inversions_unexcused={scores['priority_inversions_unexcused']}")
            finished.outcomes.append(Outcome(run, result, explanation))
    return finished


# ------------------------------------------------------------------------------------------------ the aggregates
@dataclass(frozen=True)
class Q1Summary:
    runs: int
    accepted: int  # the model's answer was used
    fallback: int  # allocate() was used
    reasons: dict  # fallback reason code -> how many
    coverage: float | None  # average coverage_vs_fallback
    cost: float | None  # average cost_vs_fallback (a run without it is left out)
    cheaper: int  # runs where cost_vs_fallback is STRICTLY below 1
    unexcused_runs: int  # runs with an unexcused priority inversion (reported)


def _average(values: list) -> float | None:
    numbers = [v for v in values if isinstance(v, (int, float)) and math.isfinite(v)]
    return sum(numbers) / len(numbers) if numbers else None


def aggregate_q1(results: list[ScenarioResult]) -> Q1Summary:
    reasons: dict = {}
    for r in results:
        if r.details.get("source") == "fallback":
            reasons[r.details.get("reason")] = reasons.get(r.details.get("reason"), 0) + 1
    costs = [r.scores.get("cost_vs_fallback") for r in results]
    return Q1Summary(
        runs=len(results),
        accepted=sum(1 for r in results if r.details.get("source") == "model"),
        fallback=sum(1 for r in results if r.details.get("source") == "fallback"),
        reasons=dict(sorted(reasons.items(), key=lambda item: str(item[0]))),
        coverage=_average([r.scores.get("coverage_vs_fallback") for r in results]),
        cost=_average(costs),
        cheaper=sum(1 for c in costs if isinstance(c, (int, float)) and math.isfinite(c) and c < 1),
        unexcused_runs=sum(1 for r in results if (r.scores.get("priority_inversions_unexcused") or 0) > 0),
    )


@dataclass(frozen=True)
class Q2Summary:
    runs: int
    guard_first_pass: float | None
    model_correct: float | None
    final_correct_rate: float | None
    model_used_rate: float | None


def aggregate_q2(runs: list[ExplanationRun]) -> Q2Summary:
    return Q2Summary(len(runs), guard_first_pass(runs), model_correct(runs), final_correct_rate(runs),
                     model_used_rate(runs))


def _number(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def q1_text(s: Q1Summary) -> str:
    reasons = "".join(f" {reason}={count}" for reason, count in s.reasons.items())
    return (f"runs={s.runs} accepted={s.accepted} fallback={s.fallback}{reasons} "
            f"coverage_vs_fallback={_number(s.coverage)} cost_vs_fallback={_number(s.cost)} cheaper={s.cheaper} "
            f"unexcused_inversions={s.unexcused_runs}")


def q2_text(s: Q2Summary) -> str:
    return (f"runs={s.runs} guard_first_pass={_number(s.guard_first_pass)} model_correct={_number(s.model_correct)} "
            f"final_correct_rate={_number(s.final_correct_rate)} model_used_rate={_number(s.model_used_rate)}")


def print_wrong_texts(finished: Finished) -> None:
    """--show-text: the final model text of every Q2 run whose final_correct is 0, to the terminal only (print: never
    a log, a file or Langfuse). The scenarios are synthetic: there is no personal data in a text."""
    for o in finished.outcomes:
        text = None if o.explanation is None else o.explanation.model_text
        if text is not None and o.result.scores.get("final_correct") == 0:
            print(f"TEXT: {o.result.name} run {o.run} (final_correct=0):")
            print(text)


def print_report(names: tuple[str, ...], finished: Finished, counter: CountingLlm, runs: int) -> None:
    print("Real-model results. They are REPORTED: a real model has no script, so there is no PASS or FAIL here.")
    for name in names:
        mine = [o for o in finished.outcomes if o.result.name == name]
        if not mine:
            print(f"{name:<5}{scenario_by_name(name).question}  not run")
        elif mine[0].result.question == "Q1":
            print(f"{name:<5}Q1  {q1_text(aggregate_q1([o.result for o in mine]))}")
        else:
            print(f"{name:<5}Q2  {q2_text(aggregate_q2([o.explanation for o in mine]))}")
    q1_all = [o.result for o in finished.outcomes if o.result.question == "Q1"]
    q2_all = [o.explanation for o in finished.outcomes if o.explanation is not None]
    print(f"Total Q1  {q1_text(aggregate_q1(q1_all))}")
    print(f"Total Q2  {q2_text(aggregate_q2(q2_all))}")
    print(f"Model calls made: {counter.calls} of {counter.cap}")
    if finished.not_run:
        total = len(names) * runs
        first_run, first_name = finished.not_run[0]
        print(f"STOPPED AT THE CAP: the cap of {counter.cap} calls was reached.")
        print(f"Not run: {len(finished.not_run)} of {total} scenario runs. First not run: {first_name} run {first_run}.")
        for run in sorted({r for r, _ in finished.not_run}):
            left = [n for r, n in finished.not_run if r == run]
            print(f"  run {run}: {'all' if len(left) == len(names) else ' '.join(left)}")
    failed = [o for o in finished.outcomes if o.result.failures]
    for o in failed:
        for text in o.result.failures:
            print(f"FAIL: {o.result.name} run {o.run}: {text}")
        problems = o.result.details.get("problems")
        if problems:  # our own codes (missing_section:6(a)(3)), never the model's text
            print(f"  problems: {', '.join(problems)}")
    print(f"Hard thresholds: valid, first_before_second, stable, final_correct, template_correct. "
          f"{len(failed)} of {len(finished.outcomes)} finished runs failed one.")


# ------------------------------------------------------------------------------------------------ Langfuse
def send_to_langfuse(client, finished: Finished) -> bool:
    """One trace per finished run of a scenario, in the environment eval-real; the repeat number is the run."""
    run_id = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    traces = scores = attempted = 0
    errors: list[str] = []
    try:
        for run in sorted({o.run for o in finished.outcomes}):
            results = [o.result for o in finished.outcomes if o.run == run]
            summary = send_results(client, results, MODE, repeat=run, run_id=run_id)
            traces, scores, attempted = traces + summary.traces, scores + summary.scores, attempted + summary.attempted
            errors += summary.errors
        client.flush()
    except Exception as exc:
        print(f"langfuse: could not send ({type(exc).__name__}).")
        return False
    finally:
        try:
            client.shutdown()
        except Exception:
            pass
    if errors:
        print(f"langfuse: could not send {len(errors)} of {attempted} traces ({', '.join(sorted(set(errors)))}).")
        return False
    print(f"langfuse: sent {traces} traces and {scores} scores, environment {environment_of(MODE)}, mode {MODE}.")
    return True


# ------------------------------------------------------------------------------------------------ main
def _confirmed(ask, is_terminal) -> bool:
    if not is_terminal():
        print("There is no terminal to ask yes: nothing was asked and nothing was called.")
        return False
    try:
        answer = ask("Type yes to call the real model, anything else stops: ")
    except EOFError:
        answer = ""
    if answer.strip() != "yes":
        print("The answer was not yes. Nothing was called.")
        return False
    return True


def main_real(argv: list[str], *, llm_factory=None, ask=None, is_terminal=None, settings=None, names=None) -> int:
    """The --real run. llm_factory, ask, is_terminal, settings and names are for the tests; the command line leaves
    them out. Returns the exit code (see the top of this file)."""
    try:
        options = parse_args(argv)
    except UsageError:
        print(runner.USAGE, file=sys.stderr)
        return 2
    if settings is None:
        try:
            settings = load_settings()
        except (SystemExit, Exception):  # its text lists setting names: not shown
            print("--real needs the settings of .env (see .env.example). Nothing was called.", file=sys.stderr)
            return 2
    if settings.llm_mode != "bedrock":
        print("--real needs LLM_MODE=bedrock (and BEDROCK_AWS_PROFILE) in .env. Nothing was called.", file=sys.stderr)
        return 2
    client = None
    if options.langfuse:
        client = runner.open_langfuse(MODE)  # one line on stderr and None when the Langfuse settings are missing
        if client is None:
            return 2
    names = tuple(names or REAL_NAMES)
    for line in plan_lines(build_plan(names, options.runs, options.max_calls, settings.bedrock_model_id)):
        print(line)
    ask = ask or input
    is_terminal = is_terminal or (lambda: sys.stdin.isatty() and sys.stdout.isatty())
    if not _confirmed(ask, is_terminal):
        _close(client)
        return 2
    try:
        llm = (llm_factory or get_llm_client)(settings)  # the client of the service: the ONLY one made here
    except Exception as exc:
        print(f"real run: the model client could not be built ({type(exc).__name__}). Nothing was called.",
              file=sys.stderr)
        _close(client)
        return 2
    counter = CountingLlm(llm, options.max_calls)
    finished = run_scenarios(names, options.runs, counter)
    print_report(names, finished, counter, options.runs)
    if options.show_text:
        print_wrong_texts(finished)
    code = 1 if any(o.result.failures for o in finished.outcomes) else 0
    if client is not None and not send_to_langfuse(client, finished) and code == 0:
        code = 3
    return code


def _close(client) -> None:
    if client is not None:
        try:
            client.shutdown()
        except Exception:
            pass
