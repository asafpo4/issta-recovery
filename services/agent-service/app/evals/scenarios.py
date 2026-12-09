"""The 23 eval scenarios of the plan (18.3, 18.8a and 18.8d), as plain data a person can read: A1 to A12 (Q1, the
allocation) and E1 to E8 (Q2, the explanation, one per situation), then E9, E10 and E11 (Q2, a rejected text). The five
minimum ones are A2, A3, A9, E1, E8.

A scenario says WHAT is special, WHICH question it answers (Q1 or Q2) and WHAT the expected result is. The runner
(runner.py) does the work with the real functions of the service; nothing is computed here. Every scenario is
synthetic: no real traveler, flight number of a real booking, or amount.

Allocation scenarios (Q1)
  flights are named F1, F2... in time order: the model's prompt uses the same labels (llm_allocation.py), so a
  scripted answer is written with the same names.
  model_answers are the scripted answers of the model, one per question: the first answer, then the answer to
  the retry if the first one is rejected. {case_id: (flights, first choice first)}. An LlmError in its place is a
  model call that fails (a timeout).
  candidate_costs: (case_id, flight, compensation in NIS) for the flights that cost something. Every other flight
  costs nothing and is exempt. Only A11 needs it: it is the one scenario where the cost decides.
  expected_*: what the guardrail must decide, and the allocation that is finally used.

Explanation scenarios (Q2)
  model_texts are scripted texts of the model: the first answer, then the answer to the retry if the first one is
  rejected (the job makes one retry). expected_first_code names the guardrail code of the first text. A citation is written {6(a)(2)}: the runner turns it into the
  marker [P1], [P2]... of the passage the law search returned, because that number depends on the search.
"""

from dataclasses import dataclass
from datetime import datetime, timezone

from app.allocation import FlightKey
from app.llm import LlmError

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
    model_answers: tuple[dict[int, tuple[str, ...]] | LlmError, ...]
    expected_source: str  # "model" or "fallback": which allocation is used
    expected_reason: str | None  # the fixed reason code of a fallback, None for the model
    expected_attempts: int  # model calls made
    expected_options: dict[int, tuple[str, ...]]  # the allocation finally used
    question: str = "Q1"
    candidate_costs: tuple[tuple[int, str, int], ...] = ()


@dataclass(frozen=True)
class ExplanationScenario:
    name: str
    title: str
    special: str
    expected: str
    situation: tuple[str, bool, bool]  # (leg, replacement flights offered, compensation owed)
    model_texts: tuple[str, ...]
    expected_from_model: bool  # the final text is the model's (True) or the fixed template (False)
    question: str = "Q2"
    # The code of the real guardrail for the FIRST scripted text, None when it is accepted at once (E1 to E8).
    expected_first_code: str | None = None


A1 = AllocationScenario(
    name="A1",
    title="Plenty of seats",
    special="Ten free seats on each of F1 and F2 and three bookings of one, two and three travelers, all of them "
            "able to use both flights. The scripted model gives every case both flights.",
    expected="Everyone gets two options. The guardrail accepts the model answer, so the model is used.",
    free_seats=(("F1", 10), ("F2", 10)),
    cases=(
        CaseData(case_id=1, passengers=1, stake=0, candidates=("F1", "F2"), no_flight_cost=0),
        CaseData(case_id=2, passengers=2, stake=300, candidates=("F1", "F2"), no_flight_cost=300),
        CaseData(case_id=3, passengers=3, stake=100, candidates=("F1", "F2"), no_flight_cost=100),
    ),
    model_answers=({1: ("F1", "F2"), 2: ("F1", "F2"), 3: ("F1", "F2")},),
    expected_source="model",
    expected_reason=None,
    expected_attempts=1,
    expected_options={1: ("F1", "F2"), 2: ("F1", "F2"), 3: ("F1", "F2")},
)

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

A4 = AllocationScenario(
    name="A4",
    title="Identical cases, one seat",
    special="One free seat on F1 and two cases that are the same in everything: one traveler, the same stake, the "
            "same candidate. The scripted model gives the seat to the lower case number.",
    expected="The lower case number (case 1) gets the seat. The model answer is accepted. The same result must "
             "come after the list of cases is shuffled (the stable score).",
    free_seats=(("F1", 1),),
    cases=(
        CaseData(case_id=1, passengers=1, stake=100, candidates=("F1",), no_flight_cost=100),
        CaseData(case_id=2, passengers=1, stake=100, candidates=("F1",), no_flight_cost=100),
    ),
    model_answers=({1: ("F1",), 2: ()},),
    expected_source="model",
    expected_reason=None,
    expected_attempts=1,
    expected_options={1: ("F1",), 2: ()},
)

A5 = AllocationScenario(
    name="A5",
    title="First choices before any second choice",
    special="Two free seats on F1 and one on F2, three single travelers who can all use both flights. Everyone can "
            "have one flight, but only if nobody takes a second one. The scripted model gives case 1 both flights "
            "and leaves case 3 with nothing.",
    expected="The guardrail rejects the answer (check_failed: the seat of case 3 went to a second choice). The "
             "fallback gives every case its first choice and nobody a second one.",
    free_seats=(("F1", 2), ("F2", 1)),
    cases=(
        CaseData(case_id=1, passengers=1, stake=0, candidates=("F1", "F2"), no_flight_cost=0),
        CaseData(case_id=2, passengers=1, stake=0, candidates=("F1", "F2"), no_flight_cost=0),
        CaseData(case_id=3, passengers=1, stake=0, candidates=("F1", "F2"), no_flight_cost=0),
    ),
    model_answers=({1: ("F1", "F2"), 2: ("F1",), 3: ()}, {1: ("F1", "F2"), 2: ("F1",), 3: ()}),
    expected_source="fallback",
    expected_reason="check_failed",
    expected_attempts=2,
    expected_options={1: ("F1",), 2: ("F1",), 3: ("F2",)},
)

A6 = AllocationScenario(
    name="A6",
    title="One case has no candidate",
    special="Two free seats on F1. Cases 1 and 3 can use F1, case 2 has no candidate flight at all. The scripted "
            "model leaves case 2 empty and serves the others.",
    expected="Case 2 gets nothing and the others are not affected: cases 1 and 3 get F1. The model answer is "
             "accepted.",
    free_seats=(("F1", 2),),
    cases=(
        CaseData(case_id=1, passengers=1, stake=0, candidates=("F1",), no_flight_cost=0),
        CaseData(case_id=2, passengers=1, stake=0, candidates=(), no_flight_cost=0),
        CaseData(case_id=3, passengers=1, stake=0, candidates=("F1",), no_flight_cost=0),
    ),
    model_answers=({1: ("F1",), 2: (), 3: ("F1",)},),
    expected_source="model",
    expected_reason=None,
    expected_attempts=1,
    expected_options={1: ("F1",), 2: (), 3: ("F1",)},
)

A7 = AllocationScenario(
    name="A7",
    title="No seats anywhere",
    special="Both flights have no free seat and two cases list them as candidates. The scripted model gives every "
            "case an empty list.",
    expected="Every case is empty and nothing is invented. The model answer is accepted.",
    free_seats=(("F1", 0), ("F2", 0)),
    cases=(
        CaseData(case_id=1, passengers=1, stake=200, candidates=("F1", "F2"), no_flight_cost=200),
        CaseData(case_id=2, passengers=2, stake=0, candidates=("F1", "F2"), no_flight_cost=0),
    ),
    model_answers=({1: (), 2: ()},),
    expected_source="model",
    expected_reason=None,
    expected_attempts=1,
    expected_options={1: (), 2: ()},
)

A8 = AllocationScenario(
    name="A8",
    title="A party that does not fit",
    special="Four free seats on F1. Case 1 is a party of six with the highest stake, cases 2 and 3 are two "
            "travelers each. The party cannot fit in any case. The scripted model serves the two small cases.",
    expected="The party gets nothing and the two small cases are served (four people). The model answer is "
             "accepted. The party is not counted as a priority inversion, because even all four seats are too few.",
    free_seats=(("F1", 4),),
    cases=(
        CaseData(case_id=1, passengers=6, stake=800, candidates=("F1",), no_flight_cost=800),
        CaseData(case_id=2, passengers=2, stake=0, candidates=("F1",), no_flight_cost=0),
        CaseData(case_id=3, passengers=2, stake=0, candidates=("F1",), no_flight_cost=0),
    ),
    model_answers=({1: (), 2: ("F1",), 3: ("F1",)},),
    expected_source="model",
    expected_reason=None,
    expected_attempts=1,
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

A10 = AllocationScenario(
    name="A10",
    title="The model is valid but serves fewer people",
    special="Two free seats on F1 and one on F2. Case 1 is one traveler who can use both flights, case 2 is two "
            "travelers who can use only F1. The scripted model gives F1 to case 1, so the two travelers cannot "
            "fit anywhere. Every rule is kept, but only one person is served.",
    expected="The guardrail rejects the answer (worse_coverage). The fallback puts case 2 on F1 and case 1 on F2: "
             "three people are served.",
    free_seats=(("F1", 2), ("F2", 1)),
    cases=(
        CaseData(case_id=1, passengers=1, stake=0, candidates=("F1", "F2"), no_flight_cost=0),
        CaseData(case_id=2, passengers=2, stake=0, candidates=("F1",), no_flight_cost=0),
    ),
    model_answers=({1: ("F1",), 2: ()}, {1: ("F1",), 2: ()}),
    expected_source="fallback",
    expected_reason="worse_coverage",
    expected_attempts=2,
    expected_options={1: ("F2",), 2: ("F1",)},
)

A11 = AllocationScenario(
    name="A11",
    title="The model is cheaper at the same coverage",
    special="One traveler who can use F1 and F2, both with seats. F1 is listed first but costs 300 NIS of "
            "compensation, F2 costs nothing. The scripted model chooses F2 first. The fallback takes the first "
            "candidate, F1.",
    expected="Both serve the same person, and the model is cheaper, so the guardrail accepts it and the model is "
             "used.",
    free_seats=(("F1", 5), ("F2", 5)),
    cases=(
        CaseData(case_id=1, passengers=1, stake=0, candidates=("F1", "F2"), no_flight_cost=0),
    ),
    model_answers=({1: ("F2", "F1")},),
    expected_source="model",
    expected_reason=None,
    expected_attempts=1,
    expected_options={1: ("F2", "F1")},
    candidate_costs=((1, "F1", 300),),
)

A12 = AllocationScenario(
    name="A12",
    title="The model times out",
    special="Two free seats on F1 and two single travelers. The scripted model call fails with a timeout, as a "
            "real call can.",
    expected="The fallback is used with the reason llm_error:timeout, after one model call. Both travelers get F1.",
    free_seats=(("F1", 2),),
    cases=(
        CaseData(case_id=1, passengers=1, stake=0, candidates=("F1",), no_flight_cost=0),
        CaseData(case_id=2, passengers=1, stake=0, candidates=("F1",), no_flight_cost=0),
    ),
    model_answers=(LlmError("timeout", "scripted timeout"),),
    expected_source="fallback",
    expected_reason="llm_error:timeout",
    expected_attempts=1,
    expected_options={1: ("F1",), 2: ("F1",)},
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

E2 = ExplanationScenario(
    name="E2",
    title="Outbound, replacement flights, no compensation",
    special="The cancelled flight is the outbound one, replacement flights are offered and no compensation sum is "
            "listed. The scripted text must not promise compensation.",
    expected="The real guardrail accepts the text, it cites 6(a)(2) and 6(c), and the fixed template is correct "
             "too.",
    situation=("outbound", True, False),
    model_texts=(
        "You may choose a refund or a replacement flight, as you prefer {6(a)(2)}. "
        "No compensation is owed here, because you were told long enough before the flight, or because the "
        "replacement flight leaves close to the original time {6(c)}.",
    ),
    expected_from_model=True,
)

E3 = ExplanationScenario(
    name="E3",
    title="Outbound, refund only, compensation owed",
    special="The cancelled flight is the outbound one, no replacement flight is offered and a compensation sum is "
            "listed. The scripted text must not offer a flight and must not weaken the compensation.",
    expected="The real guardrail accepts the text, it cites 6(a)(2) and 6(a)(3), and the fixed template is "
             "correct too. The text offers no flight.",
    situation=("outbound", False, True),
    model_texts=(
        "You are entitled to a refund of your ticket {6(a)(2)}. "
        "You are also entitled to the compensation listed above, as set in the first schedule of the law "
        "{6(a)(3)}.",
    ),
    expected_from_model=True,
)

E4 = ExplanationScenario(
    name="E4",
    title="Outbound, refund only, no compensation",
    special="The cancelled flight is the outbound one, no replacement flight is offered and no compensation sum is "
            "listed. The scripted text speaks about the refund only.",
    expected="The real guardrail accepts the text, it cites 6(a)(2) and 6(c), and the fixed template is correct "
             "too. The text offers no flight and promises no compensation.",
    situation=("outbound", False, False),
    model_texts=(
        "You are entitled to a refund of your ticket {6(a)(2)}. "
        "Compensation is not owed here, because you were told long enough before the flight {6(c)}.",
    ),
    expected_from_model=True,
)

E5 = ExplanationScenario(
    name="E5",
    title="Return, replacement flights, compensation owed",
    special="The cancelled flight is the return one, replacement flights are offered and a compensation sum is "
            "listed. The scripted text must also say that the refund of a return flight is reduced.",
    expected="The real guardrail accepts the text, it cites 6(a)(2), 3(b)(2) and 6(a)(3), and the fixed template "
             "is correct too.",
    situation=("return", True, True),
    model_texts=(
        "You may choose a refund or a replacement flight, as you prefer {6(a)(2)}. "
        "For the return flight of a round-trip ticket the refund is only a reduced part of the ticket {3(b)(2)}. "
        "You are also entitled to the compensation listed above {6(a)(3)}.",
    ),
    expected_from_model=True,
)

E6 = ExplanationScenario(
    name="E6",
    title="Return, replacement flights, no compensation",
    special="The cancelled flight is the return one, replacement flights are offered and no compensation sum is "
            "listed. The scripted text must say that the refund is reduced and must not promise compensation.",
    expected="The real guardrail accepts the text, it cites 6(a)(2), 3(b)(2) and 6(c), and the fixed template is "
             "correct too.",
    situation=("return", True, False),
    model_texts=(
        "You may choose a refund or a replacement flight, as you prefer {6(a)(2)}. "
        "For the return flight of a round-trip ticket the refund is only a reduced part of the ticket {3(b)(2)}. "
        "Compensation is not owed here, because you were told long enough before the flight {6(c)}.",
    ),
    expected_from_model=True,
)

E7 = ExplanationScenario(
    name="E7",
    title="Return, refund only, compensation owed",
    special="The cancelled flight is the return one, no replacement flight is offered and a compensation sum is "
            "listed. The scripted text must say that the refund is reduced, offer no flight and not weaken the "
            "compensation.",
    expected="The real guardrail accepts the text, it cites 6(a)(2), 3(b)(2) and 6(a)(3), and the fixed template "
             "is correct too. The text says 'a reduced part', because the guardrail rejects the word 'half' "
             "(every number word); only the fixed template says half.",
    situation=("return", False, True),
    model_texts=(
        "You are entitled to a refund {6(a)(2)}. "
        "For the return flight of a round-trip ticket the refund is only a reduced part of the ticket {3(b)(2)}. "
        "You are also entitled to the compensation listed above {6(a)(3)}.",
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

E9 = ExplanationScenario(
    name="E9",
    title="Outbound, replacement flights, compensation owed: the first text is rejected",
    special="The same situation as E1. The first scripted text writes a sum of money (500 shekels), which the "
            "model may not write. The second scripted text is the answer to the retry and is correct.",
    expected="The real guardrail rejects the first text with the code digit (a digit is in the text). The retry is "
             "accepted, so the final text is the model's (from_model=1, first_try=no) and it is correct.",
    situation=("outbound", True, True),
    model_texts=(
        "You may choose a refund or a replacement flight, as you prefer {6(a)(2)}. "
        "You will receive 500 shekels as compensation {6(a)(3)}.",
        "You may choose a refund or a replacement flight, as you prefer {6(a)(2)}. "
        "You are entitled to the compensation set in the first schedule of the law {6(a)(3)}. "
        "No compensation is owed when you were told long enough before the flight {6(c)}.",
    ),
    expected_from_model=True,
    expected_first_code="digit",
)

E10 = ExplanationScenario(
    name="E10",
    title="Return, refund only, no compensation: both texts are rejected",
    special="The same situation as E8. The first scripted text promises something (it says the reduced refund is "
            "guaranteed). The second scripted text, the answer to the retry, names a day (tomorrow). The model "
            "may do neither.",
    expected="The real guardrail rejects the first text with the code commitment_word and the second with the "
             "code date_word. The fixed template is the final text (from_model=0, first_try=no) and it is "
             "correct.",
    situation=("return", False, False),
    model_texts=(
        "You are entitled to a refund {6(a)(2)}. "
        "For the return flight of a round-trip ticket the refund is only a reduced part of the ticket {3(b)(2)}, "
        "which is guaranteed {6(c)}.",
        "You are entitled to a refund {6(a)(2)}. Your refund will arrive tomorrow {3(b)(2)}. "
        "Compensation is not owed here, because you were told long enough before the flight {6(c)}.",
    ),
    expected_from_model=False,
    expected_first_code="commitment_word",
)

E11 = ExplanationScenario(
    name="E11",
    title="Outbound, replacement flights, compensation owed: the first text leaves out a required section",
    special="The same situation as E1 and E9. The first scripted text is well formed (no digit, no amount, a "
            "citation) but cites only 6(a)(2) and 6(c): it never cites 6(a)(3), the compensation. The old guardrail "
            "let such a text through. The second scripted text is the answer to the retry and is correct.",
    expected="The real guardrail rejects the first text with the code missing_section. The retry is accepted, so "
             "the final text is the model's (from_model=1, first_try=no) and it is correct.",
    situation=("outbound", True, True),
    model_texts=(
        "You may choose a refund or a replacement flight, as you prefer {6(a)(2)}. "
        "No compensation is owed when you were told long enough before the flight {6(c)}.",
        "You may choose a refund or a replacement flight, as you prefer {6(a)(2)}. "
        "You are entitled to the compensation set in the first schedule of the law {6(a)(3)}. "
        "No compensation is owed when you were told long enough before the flight {6(c)}.",
    ),
    expected_from_model=True,
    expected_first_code="missing_section",
)

SCENARIOS: tuple = (A1, A2, A3, A4, A5, A6, A7, A8, A9, A10, A11, A12, E1, E2, E3, E4, E5, E6, E7, E8, E9, E10, E11)


def scenario_by_name(name: str):
    """The scenario with this name. Raises KeyError for an unknown name."""
    for scenario in SCENARIOS:
        if scenario.name == name:
            return scenario
    raise KeyError(name)
