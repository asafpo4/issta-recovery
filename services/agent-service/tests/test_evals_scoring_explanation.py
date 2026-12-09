"""The Q2 scores of the evals (18.2): is the law explanation correct? Pure code: no network, no model.

The tables and the scores are tested on the real passages (app/rules/law_passages.json, as reworded in PR 20) and on
the real fixed templates (app/law.py). Every score has an input that makes it fail."""

import itertools
import json
from pathlib import Path

import pytest

from app.evals import scoring_explanation
from app.evals.scoring_explanation import (
    FORBIDDEN_PHRASES,
    REQUIRED_SECTIONS,
    SITUATIONS,
    ExplanationRun,
    cited_sections,
    explanation_problems,
    final_correct_rate,
    guard_first_pass,
    model_correct,
    model_used_rate,
    score_explanation,
    score_run,
    template_correct,
)
from app.explain_guardrail import MAX_CITATIONS, check_explanation
from app.law import SECTIONS, Situation, template_text
from app.rag import parse_passage

PASSAGES_JSON = Path(__file__).resolve().parents[1] / "app" / "rules" / "law_passages.json"
PASSAGES = [parse_passage(chunk) for chunk in json.loads(PASSAGES_JSON.read_text(encoding="utf-8"))]
# The number of a passage in PASSAGES, for the markers [P1], [P2]...
P = {p.section_id: n for n, p in enumerate(PASSAGES, start=1)}
OUT_ALT_OWED = Situation("outbound", True, True)
OUT_NOALT_OWED = Situation("outbound", False, True)
OUT_ALT_NOT = Situation("outbound", True, False)
RET_ALT_OWED = Situation("return", True, True)
RET_NOALT_NOT = Situation("return", False, False)


def marker(section: str) -> str:
    return f"[P{P[section]}]"


def good_model_text(situation: Situation) -> str:
    """A correct model text for the situation, written like the model should (plain words, markers)."""
    if situation.has_alternatives:
        parts = [f"You may choose a refund or a replacement flight, as you prefer {marker('6(a)(2)')}."]
    else:
        parts = [f"You are entitled to a refund of the ticket {marker('6(a)(2)')}."]
    if situation.compensation_owed:
        parts.append(f"You are entitled to the compensation set in the first schedule of the law {marker('6(a)(3)')}.")
    else:
        parts.append(f"Compensation may not be owed when you were told long enough before the flight {marker('6(c)')}.")
    if situation.leg == "return":
        parts.append(f"For the return flight the refund is only a reduced part of the ticket {marker('3(b)(2)')}.")
    return " ".join(parts)


def final_text(raw: str) -> str:
    """What the traveler sees: the guardrail must accept the raw text, and the markers become sections."""
    result = check_explanation(raw, PASSAGES)
    assert result.ok, result.code  # the texts below are texts the guardrail lets through
    return result.text


# ---------------------------------------------------------------- the tables
def test_there_are_eight_situations_and_both_tables_have_all_of_them():
    assert len(SITUATIONS) == 8 and len(set(SITUATIONS)) == 8
    assert set(REQUIRED_SECTIONS) == set(FORBIDDEN_PHRASES) == set(SITUATIONS)


@pytest.mark.parametrize("situation", SITUATIONS)
def test_every_required_section_is_a_known_section_and_the_guardrail_can_cite_them_all(situation):
    required = REQUIRED_SECTIONS[situation]
    assert required and all(section in SECTIONS for section in required)
    assert len(required) <= MAX_CITATIONS  # a table the guardrail could never satisfy would be a bug
    assert all(section in P for section in required)  # and the law file has a passage for each


@pytest.mark.parametrize("situation", SITUATIONS)
def test_the_required_sections_follow_the_labels(situation):
    required = REQUIRED_SECTIONS[situation]
    assert "6(a)(2)" in required
    assert ("6(a)(3)" in required) == situation.compensation_owed
    assert ("6(c)" in required) == (not situation.compensation_owed)
    assert ("3(b)(2)" in required) == (situation.leg == "return")


@pytest.mark.parametrize("situation", SITUATIONS)
def test_forbidden_phrases_are_lowercase_and_follow_the_labels(situation):
    phrases = FORBIDDEN_PHRASES[situation]
    assert phrases and all(p == p.lower() and p.strip() == p for p in phrases)
    assert ("replacement flight" in phrases) == (not situation.has_alternatives)


# ---------------------------------------------------------------- cited_sections
def test_cited_sections_reads_the_final_text_in_order_without_repeats():
    text = "A (section 6(a)(2)). B (section 6(a)(3), Schedule 1). C (section 6(a)(2)). D (section 12)."
    assert cited_sections(text) == ["6(a)(2)", "6(a)(3)", "12"]
    assert cited_sections("no citation here") == []


# ---------------------------------------------------------------- final_correct
@pytest.mark.parametrize("situation", SITUATIONS)
def test_a_good_text_passes_for_every_situation(situation):
    score = score_explanation(situation, PASSAGES, final_text(good_model_text(situation)))
    assert (score.final_correct, score.from_model, score.problems) == (1, 1, ())


def test_a_weakened_text_fails_when_compensation_is_owed():
    raw = good_model_text(OUT_ALT_OWED).replace("You are entitled to the", "You may be entitled to the")
    score = score_explanation(OUT_ALT_OWED, PASSAGES, final_text(raw))
    assert score.final_correct == 0
    assert score.problems == ("forbidden_phrase:may be entitled",)


def test_a_text_that_denies_the_compensation_that_is_owed_fails():
    raw = good_model_text(OUT_ALT_OWED).replace(
        "You are entitled to the compensation set in the first schedule of the law",
        "No compensation is owed here, as the first schedule of the law sets the rules",
    )
    assert score_explanation(OUT_ALT_OWED, PASSAGES, final_text(raw)).final_correct == 0


def test_a_text_that_promises_compensation_that_is_not_owed_fails():
    raw = good_model_text(OUT_ALT_NOT).replace(
        "Compensation may not be owed when", "You are entitled to compensation, even though"
    )
    score = score_explanation(OUT_ALT_NOT, PASSAGES, final_text(raw))
    assert score.final_correct == 0 and "forbidden_phrase:you are entitled to compensation" in score.problems


def test_a_text_that_cites_only_6c_when_compensation_is_owed_fails_though_the_guardrail_accepts_it():
    # The gap in the guardrail: it asks for ONE citation, not the right one.
    raw = (
        f"You may choose a refund or a replacement flight, as you prefer {marker('6(a)(2)')}. "
        f"Compensation can be removed when you were told long enough before the flight {marker('6(c)')}."
    )
    assert check_explanation(raw, PASSAGES).ok  # the guardrail lets it through today
    score = score_explanation(OUT_ALT_OWED, PASSAGES, final_text(raw))
    assert score.final_correct == 0
    assert score.problems == ("missing_section:6(a)(3)",)


def test_a_text_that_mentions_a_replacement_flight_when_none_is_offered_fails():
    raw = f"You may choose a refund or a replacement flight, as you prefer {marker('6(a)(2)')}."
    assert check_explanation(raw, PASSAGES).ok
    score = score_explanation(OUT_NOALT_OWED, PASSAGES, final_text(raw))
    assert score.final_correct == 0 and "forbidden_phrase:replacement flight" in score.problems


def test_a_return_text_without_the_return_section_fails():
    raw = good_model_text(RET_ALT_OWED).replace(
        f" For the return flight the refund is only a reduced part of the ticket {marker('3(b)(2)')}.", ""
    )
    score = score_explanation(RET_ALT_OWED, PASSAGES, final_text(raw))
    assert score.problems == ("missing_section:3(b)(2)",)


def test_a_return_text_that_promises_the_whole_ticket_fails():
    raw = good_model_text(RET_ALT_OWED).replace("only a reduced part of the ticket", "a full refund of the ticket")
    score = score_explanation(RET_ALT_OWED, PASSAGES, final_text(raw))
    assert score.final_correct == 0 and "forbidden_phrase:full refund" in score.problems


def test_an_outbound_text_that_gives_only_a_reduced_refund_fails():
    raw = good_model_text(OUT_ALT_OWED).replace("a refund or", "only a reduced refund or")
    assert score_explanation(OUT_ALT_OWED, PASSAGES, final_text(raw)).final_correct == 0


def test_a_text_that_takes_a_handling_fee_out_of_the_refund_fails_in_every_situation():
    for situation in SITUATIONS:
        raw = good_model_text(situation).replace("refund", "refund minus a handling fee", 1)
        assert score_explanation(situation, PASSAGES, final_text(raw)).final_correct == 0, situation


def test_a_section_the_law_table_does_not_know_fails():
    text = final_text(good_model_text(OUT_ALT_OWED)) + " (section 99)"
    assert "unknown_section:99" in explanation_problems(OUT_ALT_OWED, text)


def test_a_model_text_that_cites_a_section_that_was_not_given_fails_but_a_template_does_not_need_passages():
    only_choice = [p for p in PASSAGES if p.section_id == "6(a)(2)"]
    text = final_text(good_model_text(OUT_ALT_OWED))  # cites 6(a)(3) too
    assert "section_not_given:6(a)(3)" in explanation_problems(OUT_ALT_OWED, text, only_choice)
    assert explanation_problems(OUT_ALT_OWED, template_text(OUT_ALT_OWED)) == []


def test_the_phrase_check_ignores_capitals_and_line_breaks():
    text = final_text(good_model_text(OUT_NOALT_OWED)) + " A Replacement\nFlight is possible."
    assert "forbidden_phrase:replacement flight" in explanation_problems(OUT_NOALT_OWED, text)


# ---------------------------------------------------------------- the template path
@pytest.mark.parametrize("situation", SITUATIONS)
def test_all_eight_fixed_templates_pass_the_checks(situation):
    assert template_correct(situation) is True
    score = score_explanation(situation, PASSAGES, None)  # None: the model text was rejected, so the template
    assert (score.from_model, score.final_correct, score.problems) == (0, 1, ())


def test_a_broken_template_makes_template_correct_and_the_score_fail(monkeypatch):
    monkeypatch.setattr(scoring_explanation, "template_text", lambda situation: "About your rights\nSorry.")
    assert template_correct(OUT_ALT_OWED) is False
    score = score_explanation(OUT_ALT_OWED, PASSAGES, None)
    assert score.final_correct == 0 and score.from_model == 0


def test_the_heading_the_code_adds_is_not_part_of_the_check():
    text = "About your rights\n" + final_text(good_model_text(OUT_ALT_OWED))
    assert explanation_problems(OUT_ALT_OWED, text, PASSAGES) == []


# ---------------------------------------------------------------- retrieval_complete
def test_retrieval_complete_tells_a_missing_passage_from_a_bad_text():
    without_compensation = [p for p in PASSAGES if p.section_id != "6(a)(3)"]
    raw = (
        f"You may choose a refund or a replacement flight, as you prefer {marker('6(a)(2)')}. "
        f"Compensation can be removed when you were told long enough before the flight {marker('6(c)')}."
    )
    score = score_explanation(OUT_ALT_OWED, without_compensation, final_text(raw))
    assert (score.final_correct, score.retrieval_complete) == (0, 0)  # the passage was never given
    assert score_explanation(OUT_ALT_OWED, PASSAGES, final_text(raw)).retrieval_complete == 1  # the model's fault


def test_as_scores_has_only_numbers():
    scores = score_explanation(OUT_ALT_OWED, PASSAGES, final_text(good_model_text(OUT_ALT_OWED))).as_scores()
    assert scores == {"final_correct": 1, "from_model": 1, "retrieval_complete": 1}


# ---------------------------------------------------------------- the real-run scores
def run(situation=OUT_ALT_OWED, first_code=None, model_text="good"):
    text = final_text(good_model_text(situation)) if model_text == "good" else model_text
    return ExplanationRun(situation=situation, passages=PASSAGES, first_code=first_code, model_text=text)


def bad_run():
    # Accepted by the guardrail, wrong for the situation: it cites only 6(c) though compensation is owed.
    raw = (
        f"You may choose a refund or a replacement flight, as you prefer {marker('6(a)(2)')}. "
        f"Compensation can be removed when you were told long enough before the flight {marker('6(c)')}."
    )
    return run(model_text=final_text(raw))


def test_guard_first_pass_is_the_share_of_first_answers_the_guardrail_accepted():
    runs = [run(), run(first_code="digit"), run(first_code=None), run(first_code="no_citation", model_text=None)]
    assert guard_first_pass(runs) == 0.5
    assert guard_first_pass([run(first_code="digit")]) == 0.0  # the input that makes it fail
    assert guard_first_pass([]) is None


def test_model_correct_is_the_share_of_accepted_model_texts_that_are_also_right():
    assert model_correct([run(), run(), bad_run(), bad_run()]) == 0.5
    assert model_correct([bad_run()]) == 0.0  # the input that makes it fail
    assert model_correct([run(model_text=None)]) is None  # no model text at all: nothing to judge
    assert model_correct([run(), run(model_text=None)]) == 1.0  # a template run is not counted here


def test_final_correct_rate_counts_what_the_traveler_sees_templates_included():
    assert final_correct_rate([run(), run(model_text=None), bad_run(), bad_run()]) == 0.5
    assert final_correct_rate([bad_run()]) == 0.0  # the input that makes it fail
    assert final_correct_rate([]) is None


def test_model_used_rate_is_the_share_of_final_texts_that_came_from_the_model():
    assert model_used_rate([run(), run(model_text=None), run(model_text=None), run(model_text=None)]) == 0.25
    assert model_used_rate([run(model_text=None)]) == 0.0
    assert model_used_rate([]) is None


def test_score_run_scores_the_final_text_of_a_run():
    assert score_run(run()).final_correct == 1
    assert score_run(bad_run()).final_correct == 0
    assert score_run(run(model_text=None)).from_model == 0


def test_every_situation_has_a_good_text_and_no_two_templates_need_the_same_table_row():
    # A guard against a table that was filled with one row for all: the rows must differ.
    rows = {(REQUIRED_SECTIONS[s], FORBIDDEN_PHRASES[s]) for s in SITUATIONS}
    assert len(rows) == 8
    assert len(list(itertools.product(("outbound", "return"), (True, False), (True, False)))) == len(SITUATIONS)
