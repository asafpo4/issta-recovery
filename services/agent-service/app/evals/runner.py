"""The offline runner of the evals (18.3): `python -m app.evals`.

It runs every scenario of scenarios.py through the REAL functions of the service, with the model scripted by
FakeLlm, prints one table, and exits 0 only when every HARD threshold passes. No network, no model, no Langfuse
(Langfuse scores come in 18.4, a real model in 18.8). The scenarios are synthetic: the output holds no personal data.

  Q1 (allocation):  choose_allocation (which calls allocate and the guardrail), then score_allocation.
  Q2 (explanation): the law search (FileRetriever and search_query), explain_once, check_explanation (one retry, as
                    the job graph does), the fixed template when the text is rejected, then score_explanation.

HARD thresholds (the exit code): valid, first_before_second, stable, priority_inversions_unexcused (Q1) and
final_correct, template_correct (Q2). They are rules, so a miss is a bug. Everything else is only REPORTED
(coverage_vs_fallback, coverage_vs_optimal, cost_vs_fallback, first-try acceptance): a real model may miss them
without the code being wrong.
"""

import json
import re
import sys
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from app.allocation import AllocationCase, AllocationProblem, FlightSeats
from app.allocation_choice import choose_allocation
from app.config import load_settings
from app.evals.langfuse_scores import environment_of, make_client, send_results
from app.evals.scenarios import (
    FLIGHT_KEYS,
    SCENARIOS,
    AllocationScenario,
    ExplanationScenario,
)
from app.evals.scoring_allocation import score_allocation
from app.evals.scoring_explanation import ExplanationRun, score_explanation, template_correct
from app.explain import explain_once
from app.explain_guardrail import check_explanation
from app.job_graph import MAX_PASSAGES, MAX_ROUNDS, search_query
from app.law import Situation
from app.llm import FakeLlm, LlmError
from app.llm_allocation import CandidateFacts, CaseFacts
from app.rag import FileRetriever

LAW_FILE = Path(__file__).resolve().parents[1] / "rules" / "law_passages.json"
HARD_THRESHOLDS = (
    "valid", "first_before_second", "stable", "priority_inversions_unexcused", "final_correct", "template_correct"
)
TARGET_COVERAGE_VS_OPTIMAL = 0.9  # report-only (the plan: mean at least 0.9)
MODE = "offline"  # the model is the scripted FakeLlm; the real-model mode is real_run.py (python -m app.evals --real)
USAGE = ("usage: python -m app.evals [--langfuse]   or   python -m app.evals --real [--langfuse] [--runs N] "
         "[--max-calls N] [--show-text]   (--real asks the real model: it prints a plan and waits for yes; "
         "--show-text prints the model text of a wrong explanation run in the terminal only, never to Langfuse, a "
         "file or a log: the scenarios are synthetic, a text holds no personal data)   or   "
         "python -m app.evals --random [--problems N] [--seed S]   (random allocation problems, offline)")
NO_LANGFUSE = "--langfuse needs the Langfuse settings in .env (see .env.example). Nothing was run and nothing was sent."
TAG = re.compile(r"\{([0-9a-z()]+)\}")  # a citation in a scripted text, like {6(a)(2)}


class ScenarioError(Exception):
    """The scenario itself is wrong (not the service): for example a scripted text cites a section that the law
    search did not return."""


@dataclass
class ScenarioResult:
    name: str
    question: str
    scores: dict  # every score of the scenario
    details: dict  # what was decided, for the table and for the tests
    failures: list[str] = field(default_factory=list)  # hard thresholds and expectations that were missed
    warnings: list[str] = field(default_factory=list)  # report-only scores below their target

    @property
    def passed(self) -> bool:
        return not self.failures


# ------------------------------------------------------------------------------------------------ Q1
def build_problem_of(scenario: AllocationScenario) -> AllocationProblem:
    return AllocationProblem(
        flights=[FlightSeats(flight=FLIGHT_KEYS[name], free=free) for name, free in scenario.free_seats],
        cases=[
            AllocationCase(
                case_id=c.case_id, passenger_count=c.passengers, stake=Decimal(c.stake),
                candidates=[FLIGHT_KEYS[name] for name in c.candidates],
            )
            for c in scenario.cases
        ],
    )


def answer_json(answer: dict) -> str:
    """A scripted answer {case_id: (flight names)} as the JSON the model is asked to write."""
    return json.dumps({"cases": [{"case_id": case_id, "options": list(flights)} for case_id, flights in answer.items()]})


def _facts(scenario: AllocationScenario) -> tuple[dict, dict]:
    # Every flight costs nothing here: only "no flight at all" costs (the case's no_flight_cost).
    # (A flight listed in candidate_costs costs compensation and is not exempt: only A11 uses it.)
    costs = {(case_id, name): Decimal(nis) for case_id, name, nis in scenario.candidate_costs}
    facts = {
        (c.case_id, FLIGHT_KEYS[name]): CandidateFacts(
            exempt=(c.case_id, name) not in costs, same_day=True, shift_minutes=0,
            compensation=costs.get((c.case_id, name), Decimal(0)),
        )
        for c in scenario.cases for name in c.candidates
    }
    case_facts = {
        c.case_id: CaseFacts(free_cancel=True, no_flight_cost=Decimal(c.no_flight_cost), no_flight_hotel_cost=Decimal(0))
        for c in scenario.cases
    }
    return facts, case_facts


def play_allocation(scenario: AllocationScenario, llm) -> tuple[dict, dict]:
    """Runs the real allocation of one scenario with the given model client. Returns (scores, details). No
    expectation is checked here: the offline run does that (run_allocation), the real run only reports."""
    problem = build_problem_of(scenario)
    facts, case_facts = _facts(scenario)
    choice = choose_allocation(problem, facts, llm, case_facts)
    scores = score_allocation(problem, choice, facts, case_facts)

    names = {key: name for name, key in FLIGHT_KEYS.items()}
    options = {entry.case_id: [names[f] for f in entry.options] for entry in choice.allocation.cases}
    details = {"source": choice.source, "reason": choice.reason, "attempts": choice.attempts, "options": options}
    return scores, details


def run_allocation(scenario: AllocationScenario) -> ScenarioResult:
    # A scripted LlmError stays as it is: FakeLlm raises it, like a call that fails.
    llm = FakeLlm([a if isinstance(a, LlmError) else answer_json(a) for a in scenario.model_answers])
    scores, details = play_allocation(scenario, llm)
    result = ScenarioResult(scenario.name, scenario.question, scores, details)

    expected = {
        "source": scenario.expected_source,
        "reason": scenario.expected_reason,
        "attempts": scenario.expected_attempts,
        "options": {case_id: list(flights) for case_id, flights in scenario.expected_options.items()},
    }
    for key, wanted in expected.items():
        if details[key] != wanted:
            result.failures.append(f"expected {key} {wanted}, got {details[key]}")
    for name in ("valid", "first_before_second", "stable", "priority_inversions_unexcused"):
        wanted = 1 if name in ("valid", "stable") else 0
        if scores[name] != wanted:
            result.failures.append(f"{name}={scores[name]} (must be {wanted})")
    if scores["coverage_vs_fallback"] < 1:
        result.warnings.append(f"coverage_vs_fallback {scores['coverage_vs_fallback']:.2f} is below 1")
    if scores["coverage_vs_optimal"] < TARGET_COVERAGE_VS_OPTIMAL:
        result.warnings.append(f"coverage_vs_optimal {scores['coverage_vs_optimal']:.2f} is below {TARGET_COVERAGE_VS_OPTIMAL}")
    if scores["cost_vs_fallback"] is not None and scores["cost_vs_fallback"] > 1:
        result.warnings.append(f"cost_vs_fallback {scores['cost_vs_fallback']:.2f} is above 1")
    return result


# ------------------------------------------------------------------------------------------------ Q2
def _with_markers(text: str, passages: list) -> str:
    """{6(a)(2)} becomes [P1], [P2]... by the place of that section among the passages the search returned."""
    numbers = {passage.section_id: n for n, passage in enumerate(passages, start=1)}

    def marker(found: re.Match) -> str:
        section = found.group(1)
        if section not in numbers:
            raise ScenarioError(f"the scripted text cites section {section}, which the law search did not return")
        return f"[P{numbers[section]}]"

    return TAG.sub(marker, text)


def play_explanation(situation: Situation, llm) -> tuple[dict, dict, ExplanationRun]:
    """Runs the real explanation steps of one situation with the given model client. Returns (scores, details, run).
    run is what the run-level scores of scoring_explanation.py need; it holds the final text and is never printed."""
    passages = FileRetriever(LAW_FILE).search(search_query(situation), MAX_PASSAGES)
    # The same two steps as the job graph: ask, check with the real guardrail, ask once more if it was rejected.
    final, first_code, rejected = None, None, None
    for attempt in range(MAX_ROUNDS):
        answer = explain_once(llm, situation, passages, rejected)
        if isinstance(answer, LlmError):
            first_code = first_code or f"llm_error:{answer.kind}"
            break
        checked = check_explanation(answer.text, passages, situation)
        if attempt == 0:
            first_code = checked.code
        if checked.ok:
            final = checked.text
            break
        rejected = checked.code

    score = score_explanation(situation, passages, final)
    scores = {**score.as_scores(), "template_correct": int(template_correct(situation))}
    details = {"from_model": score.from_model, "first_try": first_code is None, "first_code": first_code,
               "problems": list(score.problems)}
    return scores, details, ExplanationRun(situation, passages, first_code, final)


def run_explanation(scenario: ExplanationScenario) -> ScenarioResult:
    situation = Situation(*scenario.situation)
    passages = FileRetriever(LAW_FILE).search(search_query(situation), MAX_PASSAGES)
    llm = FakeLlm([_with_markers(text, passages) for text in scenario.model_texts])
    scores, details, _ = play_explanation(situation, llm)
    first_code = details["first_code"]
    score_problems = details["problems"]
    result = ScenarioResult(scenario.name, scenario.question, scores, details)

    if bool(scores["from_model"]) != scenario.expected_from_model:
        result.failures.append(f"expected from_model {int(scenario.expected_from_model)}, got {scores['from_model']}"
                               f" (the guardrail said {first_code})")
    if first_code != scenario.expected_first_code:
        result.failures.append(f"expected first_code {scenario.expected_first_code}, got {first_code}")
    if scores["final_correct"] != 1:
        result.failures.append(f"final_correct=0: {', '.join(score_problems)}")
    if scores["template_correct"] != 1:
        result.failures.append("template_correct=0")
    if first_code is not None:
        result.warnings.append(f"the first model text was rejected: {first_code}")
    if not scores["retrieval_complete"]:
        result.warnings.append("the law search missed a required section")
    return result


# ------------------------------------------------------------------------------------------- run and print
def run_scenario(scenario) -> ScenarioResult:
    """Runs one scenario. Raises ScenarioError when the scenario itself is wrong."""
    if isinstance(scenario, AllocationScenario):
        return run_allocation(scenario)
    return run_explanation(scenario)


def run_all() -> list[ScenarioResult]:
    results = []
    for scenario in SCENARIOS:
        try:
            results.append(run_scenario(scenario))
        except ScenarioError as exc:
            result = ScenarioResult(scenario.name, scenario.question, {}, {})
            result.failures.append(f"scenario error: {exc}")
            results.append(result)
    return results


def _scores_text(result: ScenarioResult) -> str:
    s, d = result.scores, result.details
    if not s:
        return "-"
    if result.question == "Q1":
        return (f"source={d['source']} reason={d['reason'] or 'none'} attempts={d['attempts']} valid={s['valid']} "
                f"coverage_vs_optimal={s['coverage_vs_optimal']:.2f} inversions={s['priority_inversions']} "
                f"unexcused={s['priority_inversions_unexcused']} first_before_second={s['first_before_second']} "
                f"stable={s['stable']}")
    return (f"from_model={s['from_model']} first_try={'yes' if d['first_try'] else 'no'} "
            f"retrieval_complete={s['retrieval_complete']} final_correct={s['final_correct']} "
            f"template_correct={s['template_correct']}")


def print_report(results: list[ScenarioResult]) -> None:
    print(f"{'Scenario':<9}{'Q':<4}{'Result':<8}Scores")
    for r in results:
        print(f"{r.name:<9}{r.question:<4}{'PASS' if r.passed else 'FAIL':<8}{_scores_text(r)}")
    for r in results:
        for text in r.failures:
            print(f"{r.name}: FAIL: {text}")
        for text in r.warnings:
            print(f"{r.name}: report only: {text}")
    failed = sum(1 for r in results if not r.passed)
    print(f"{len(results)} scenarios: {len(results) - failed} passed, {failed} failed. "
          f"Hard thresholds: {', '.join(HARD_THRESHOLDS)}.")


def open_langfuse(mode: str = MODE):
    """The Langfuse client for --langfuse, or None after ONE line on stderr. The line names no key and no value:
    only that the settings are missing, or the class name of the error."""
    try:
        settings = load_settings()
    except (SystemExit, Exception):  # load_settings exits with a text that lists the setting names: not shown
        print(NO_LANGFUSE, file=sys.stderr)
        return None
    if not settings.langfuse_enabled:
        print(NO_LANGFUSE, file=sys.stderr)
        return None
    try:
        return make_client(settings, mode)
    except Exception as exc:
        print(f"--langfuse: the Langfuse client could not be built ({type(exc).__name__}). Nothing was sent.",
              file=sys.stderr)
        return None


def send_to_langfuse(client, results: list[ScenarioResult]) -> bool:
    """Sends the results and prints one line. True when everything was sent. Always shuts the client down."""
    try:
        summary = send_results(client, results, MODE)
        client.flush()
    except Exception as exc:
        print(f"langfuse: could not send ({type(exc).__name__}).")
        return False
    finally:
        try:
            client.shutdown()
        except Exception:
            pass
    if summary.errors:
        names = ", ".join(sorted(set(summary.errors)))
        print(f"langfuse: could not send {len(summary.errors)} of {summary.attempted} traces ({names}).")
        return False
    print(f"langfuse: sent {summary.traces} traces and {summary.scores} scores, "
          f"environment {environment_of(MODE)}, mode {MODE}.")
    return True


def main(argv: list[str] | None = None) -> int:
    """0 when every scenario passes its hard thresholds, 1 when one does not, 2 for a wrong command line or missing
    Langfuse settings (nothing runs then), 3 when the scenarios pass but the scores could not be sent."""
    argv = sys.argv[1:] if argv is None else argv
    if "--real" in argv:
        from app.evals import real_run  # only here: the offline run never loads the real mode

        return real_run.main_real(argv)
    if "--random" in argv:
        from app.evals import random_problems  # only here: the offline run never loads the random problems

        return random_problems.main_random(argv)
    if argv not in ([], ["--langfuse"]):
        print(USAGE, file=sys.stderr)
        return 2
    client = None
    if argv:
        client = open_langfuse()
        if client is None:
            return 2
    results = run_all()
    print_report(results)
    code = 0 if all(r.passed for r in results) else 1
    if client is not None and not send_to_langfuse(client, results) and code == 0:
        code = 3
    return code
