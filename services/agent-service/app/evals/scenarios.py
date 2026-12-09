"""The eval scenarios (18.3), as plain data a person can read. This step has the five minimum ones of the plan:
A2, A3, A9 (Q1, the allocation) and E1, E8 (Q2, the explanation). The other fifteen come in 18.8.

A scenario says WHAT is special, WHICH question it answers (Q1 or Q2) and WHAT the expected result is. The runner
(runner.py) does the work with the real functions of the service; nothing is computed here. Every scenario is
synthetic: no real traveler, flight number of a real booking, or amount.

Allocation scenarios (Q1)
  flights are named F1, F2... in time order: the model's prompt uses the same labels (llm_allocation.py), so a
  scripted answer is written with the same names.
  model_answers are the scripted answers of the model, one per question: the first answer, then the answer to
  the retry if the first one is rejected. {case_id: (flights, first choice first)}.
  expected_*: what the guardrail must decide, and the allocation that is finally used.

Explanation scenarios (Q2)
  model_texts are scripted texts of the model. A citation is written {6(a)(2)}: the runner turns it into the
  marker [P1], [P2]... of the passage the law search returned, because that number depends on the search.
"""

from dataclasses import dataclass
from datetime import datetime, timezone

from app.allocation import FlightKey

UTC = timezone.utc
# In time order: F1 is the earliest. The labels of the prompt are made by time, so these names ARE the labels.
FLIGHT_KEYS: dict[str, FlightKey] = {
    "F1": FlightKey(flight_number="9002", direction="D", scheduled_time=datetime(2026, 12, 22, 12, 0, tzinfo=UTC)),
    "F2": FlightKey(flight_number="9003", direction="D", scheduled_time=datetime(2026, 12, 23, 7, 0, tzinfo=UTC)),
}


@dataclass(frozen=True)
class CaseData:
    case_id: int
    passengers: int
    stake: int  # NIS: how much more this booking costs without its best flight (priority.py)
    candidates: tuple[str, ...]  # flight names, best first
    # NIS if it gets no flight. Here every flight costs 0, so this equals the stake (stake = cost without the best
    # flight minus the cost with it), and the costs the model is judged by agree with the stakes.
    no_flight_cost: int


@dataclass(frozen=True)
class AllocationScenario:
    name: str
    title: str
    special: str  # what is special about it
    expected: str  # the expected result, in words
    free_seats: tuple[tuple[str, int], ...]  # (flight name, free seats)
    cases: tuple[CaseData, ...]
    model_answers: tuple[dict[int, tuple[str, ...]], ...]
    expected_source: str  # "model" or "fallback": which allocation is used
    expected_reason: str | None  # the fixed reason code of a fallback, None for the model
    expected_attempts: int  # model calls made
    expected_options: dict[int, tuple[str, ...]]  # the allocation finally used
    question: str = "Q1"


@dataclass(frozen=True)
class ExplanationScenario:
    name: str
    title: str
    special: str
    expected: str
    situation: tuple[str, bool, bool]  # (leg, replacement flights offered, compensation owed)
    model_texts: tuple[str, ...]
    expected_from_model: bool  # the scripted text must pass the real guardrail
    question: str = "Q2"


A2 = AllocationScenario(
    name="A2",
    title="Scarce seat, different stakes",
    special="One free seat on F1 and two single travelers who both want it. The second one would lose 500 NIS "
            "without it, the first nothing. The scripted model gives the seat to the second one.",
    expected="The seat goes to the higher stake (case 2). The guardrail accepts the model answer, so the model "
             "is used.",
    free_seats=(("F1", 1),),
    cases=(
        CaseData(case_id=1, passengers=1, stake=0, candidates=("F1",), no_flight_cost=0),
        CaseData(case_id=2, passengers=1, stake=500, candidates=("F1",), no_flight_cost=500),
    ),
    model_answers=({1: (), 2: ("F1",)},),
    expected_source="model",
    expected_reason=None,
    expected_attempts=1,
    expected_options={1: (), 2: ("F1",)},
)

A3 = AllocationScenario(
    name="A3",
    title="People before money",
    special="Four free seats on F1. Case 1 is one traveler who would lose 900 NIS without a seat. Cases 2 and 3 "
            "are two travelers each. After case 1 takes its seat only three are left, so only one of the others "
            "fits. The scripted model follows the stake.",
    expected="More people are served: cases 2 and 3 get the seats and case 1 none. The model answer is rejected "
             "(worse_coverage) and the fallback serves four people instead of three.",
    free_seats=(("F1", 4),),
    cases=(
        CaseData(case_id=1, passengers=1, stake=900, candidates=("F1",), no_flight_cost=900),
        CaseData(case_id=2, passengers=2, stake=0, candidates=("F1",), no_flight_cost=0),
        CaseData(case_id=3, passengers=2, stake=0, candidates=("F1",), no_flight_cost=0),
    ),
    model_answers=({1: ("F1",), 2: ("F1",), 3: ()}, {1: ("F1",), 2: ("F1",), 3: ()}),
    expected_source="fallback",
    expected_reason="worse_coverage",
    expected_attempts=2,
    expected_options={1: (), 2: ("F1",), 3: ("F1",)},
)

A9 = AllocationScenario(
    name="A9",
    title="The model overbooks a flight",
    special="One free seat on F1, two single travelers. The scripted model gives the one seat to both.",
    expected="The guardrail rejects the answer (check_failed) and the fallback gives the seat to case 1.",
    free_seats=(("F1", 1),),
    cases=(
        CaseData(case_id=1, passengers=1, stake=0, candidates=("F1",), no_flight_cost=0),
        CaseData(case_id=2, passengers=1, stake=0, candidates=("F1",), no_flight_cost=0),
    ),
    model_answers=({1: ("F1",), 2: ("F1",)}, {1: ("F1",), 2: ("F1",)}),
    expected_source="fallback",
    expected_reason="check_failed",
    expected_attempts=2,
    expected_options={1: ("F1",), 2: ()},
)

E1 = ExplanationScenario(
    name="E1",
    title="Outbound, replacement flights, compensation owed",
    special="The cancelled flight is the outbound one, replacement flights are offered and a compensation sum is "
            "listed. The scripted text cites the choice, the compensation and the exemption.",
    expected="The real guardrail accepts the text, it cites 6(a)(2) and 6(a)(3), and the fixed template is "
             "correct too.",
    situation=("outbound", True, True),
    model_texts=(
        "You may choose a refund or a replacement flight, as you prefer {6(a)(2)}. "
        "You are entitled to the compensation set in the first schedule of the law {6(a)(3)}. "
        "No compensation is owed when you were told long enough before the flight {6(c)}.",
    ),
    expected_from_model=True,
)

E8 = ExplanationScenario(
    name="E8",
    title="Return, refund only, no compensation",
    special="The cancelled flight is the return one, no replacement flight is offered and no compensation is "
            "listed. The scripted text must not offer a flight and must not promise compensation.",
    expected="The real guardrail accepts the text, it cites 6(a)(2), 6(c) and 3(b)(2), and the fixed template is "
             "correct too.",
    situation=("return", False, False),
    model_texts=(
        "You are entitled to a refund {6(a)(2)}. "
        "For the return flight the refund is only a reduced part of the ticket {3(b)(2)}. "
        "Compensation may not be owed when you were told long enough before the flight {6(c)}.",
    ),
    expected_from_model=True,
)

SCENARIOS: tuple = (A2, A3, A9, E1, E8)


def scenario_by_name(name: str):
    """The scenario with this name. Raises KeyError for an unknown name."""
    for scenario in SCENARIOS:
        if scenario.name == name:
            return scenario
    raise KeyError(name)
