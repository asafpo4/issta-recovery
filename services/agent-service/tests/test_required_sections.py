"""18.8d: the sections a model text must cite in each situation. One table in app/law.py, used by the guardrail, the
prompt and the evals. No model, no network."""

import itertools
import re

import pytest

from app.evals.scoring_explanation import REQUIRED_SECTIONS, SITUATIONS
from app.explain import build_explain_prompt, explain_once
from app.explain_guardrail import MAX_CITATIONS, RULES, check_explanation
from app.law import Passage, Situation, required_sections, template_text
from app.llm import FakeLlm

ALL = [
    Passage("6(a)(2)", "refund or replacement flight, as the passenger chooses"),
    Passage("6(a)(3)", "compensation for a cancelled flight"),
    Passage("3(b)(2)", "the refund of the return flight is a reduced part"),
    Passage("6(c)", "no compensation when notice was early"),
    Passage("6(b)", "reduced compensation"),
]
NUMBER = {p.section_id: n for n, p in enumerate(ALL, start=1)}
OUTBOUND_OWED = Situation("outbound", True, True)
RETURN_OWED = Situation("return", True, True)
RETURN_NOT_OWED = Situation("return", False, False)

# The table as the eval had it before 18.8d, written out by hand.
OLD_TABLE = {
    ("outbound", True): ("6(a)(2)", "6(a)(3)"), ("outbound", False): ("6(a)(2)", "6(c)"),
    ("return", True): ("6(a)(2)", "6(a)(3)", "3(b)(2)"), ("return", False): ("6(a)(2)", "6(c)", "3(b)(2)"),
}


def text_citing(*sections: str) -> str:
    """A text that passes every other rule and cites exactly these sections."""
    plain = "You may choose a refund or a replacement flight, as you prefer"
    return ". ".join(f"{plain} {''.join(f'[P{NUMBER[s]}]' for s in [s])}" for s in sections) + "."


def check(text, situation):
    return check_explanation(text, ALL, situation)


# ---------------------------------------------------------------- the table
@pytest.mark.parametrize("situation", SITUATIONS)
def test_required_sections_equals_the_old_table_for_all_eight_situations(situation):
    assert required_sections(situation) == OLD_TABLE[(situation.leg, situation.compensation_owed)]
    assert REQUIRED_SECTIONS[situation] == required_sections(situation)  # the eval imports it, no copy


def test_there_are_eight_situations_and_the_longest_list_is_three():
    assert len(SITUATIONS) == 8
    assert max(len(required_sections(s)) for s in SITUATIONS) == 3 == MAX_CITATIONS
    assert len(required_sections(RETURN_OWED)) == 3


def test_the_eval_keeps_no_copy_of_the_rule():
    import app.evals.scoring_explanation as scoring

    assert not hasattr(scoring, "_required")


def test_every_required_section_is_one_the_template_cites():
    for situation in SITUATIONS:
        for section in required_sections(situation):
            assert f"section {section}" in template_text(situation)


# ---------------------------------------------------------------- the guardrail
def test_the_new_rule_is_the_last_rule_and_has_the_code_missing_section():
    assert RULES[-1][0] == "missing_section" and [c for c, _ in RULES].count("missing_section") == 1


@pytest.mark.parametrize("situation", SITUATIONS)
def test_a_text_with_every_required_section_is_accepted(situation):
    result = check(text_citing(*required_sections(situation)), situation)
    assert result.ok and result.code is None


@pytest.mark.parametrize("situation", SITUATIONS)
def test_a_text_missing_any_one_required_section_is_rejected(situation):
    needed = required_sections(situation)
    for left_out in needed:
        result = check(text_citing(*(s for s in needed if s != left_out)), situation)
        assert (result.ok, result.code, result.text) == (False, "missing_section", "")


def test_a_text_that_cites_only_6c_while_compensation_is_owed_is_now_rejected():
    text = text_citing("6(a)(2)", "6(c)")
    assert check_explanation(text, ALL).ok  # the old call: it passed
    assert check(text, OUTBOUND_OWED).code == "missing_section"


def test_a_return_text_without_3b2_is_rejected():
    assert check(text_citing("6(a)(2)", "6(a)(3)"), RETURN_OWED).code == "missing_section"
    assert check(text_citing("6(a)(2)", "6(c)"), RETURN_NOT_OWED).code == "missing_section"


def test_extra_cited_sections_do_not_matter_when_the_limit_is_kept():
    assert check(text_citing("6(a)(2)", "6(a)(3)", "6(c)"), OUTBOUND_OWED).ok


def test_the_old_rules_come_first_so_their_codes_do_not_change():
    assert check("You get 600 back [P1].", OUTBOUND_OWED).code in {"too_short", "digit"}
    assert check("A plain sentence with no marker at all, long enough to pass the length rule.",
                 OUTBOUND_OWED).code == "no_citation"
    assert check(text_citing("6(a)(2)") + " It is certain [P2].", OUTBOUND_OWED).code != "missing_section"


def test_a_call_without_a_situation_skips_the_check_like_before():
    assert check_explanation(text_citing("6(c)"), ALL).ok


def test_a_required_section_that_the_search_did_not_return_is_not_demanded():
    only = [Passage("6(a)(2)", "refund or replacement"), Passage("6(c)", "no compensation")]
    text = "You may choose a refund or a replacement flight, as you prefer [P1]. Nothing more is owed here [P2]."
    assert check_explanation(text, only, OUTBOUND_OWED).ok  # 6(a)(3) is not among the passages


def test_the_check_looks_at_the_cited_passages_not_at_the_words():
    text = "You may choose a refund or a replacement flight, as you prefer [P1]. Compensation is owed [P4]."
    assert check(text, OUTBOUND_OWED).code == "missing_section"  # P4 is 6(c): the words do not count


# ---------------------------------------------------------------- the retry and the template (the job's flow)
def test_after_one_rejected_text_the_retry_is_asked_with_the_hint_and_can_be_accepted():
    bad, good = text_citing("6(a)(2)", "6(c)"), text_citing("6(a)(2)", "6(a)(3)")
    llm = FakeLlm([bad, good])
    first = explain_once(llm, OUTBOUND_OWED, ALL)
    verdict = check(first.text, OUTBOUND_OWED)
    assert verdict.code == "missing_section"
    second = explain_once(llm, OUTBOUND_OWED, ALL, verdict.code)
    assert "previous answer was rejected" in llm.prompts[1] and "previous answer" not in llm.prompts[0]
    assert check(second.text, OUTBOUND_OWED).ok


def test_after_two_rejected_texts_the_graph_uses_the_template_and_logs_the_code(settings, caplog):
    import logging

    from app.rag import FakeRetriever
    from tests.test_job_graph_explain import ALLOCATION, explanation, run, two_outbound_cases

    caplog.set_level(logging.INFO)
    two = [Passage("6(a)(2)", "refund or replacement flight"), Passage("6(a)(3)", "compensation is owed"),
           Passage("6(c)", "no compensation after early notice")]
    bad = "You may choose a refund or a replacement flight, as you prefer [P1]. Early notice removes it [P3]."
    good = "You may choose a refund or a replacement flight [P1]. Compensation is owed to each passenger [P2]."
    llm = FakeLlm([ALLOCATION, bad, bad, good])  # the good one must never be asked for
    trips = run(settings, llm, FakeRetriever(two), two_outbound_cases())
    assert len(llm.prompts) == 3
    assert explanation(trips, 1) == template_text(OUTBOUND_OWED)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("explanations:")]
    assert lines == ["explanations: model=0 template=1 calls=2 rag=ragflow rejected={missing_section:2}"]


def test_after_one_rejected_text_the_graph_retries_and_uses_the_model_text(settings):
    from app.rag import FakeRetriever
    from tests.test_job_graph_explain import ALLOCATION, explanation, run, two_outbound_cases

    two = [Passage("6(a)(2)", "refund or replacement flight"), Passage("6(a)(3)", "compensation is owed"),
           Passage("6(c)", "no compensation after early notice")]
    bad = "You may choose a refund or a replacement flight, as you prefer [P1]. Early notice removes it [P3]."
    good = "You may choose a refund or a replacement flight [P1]. Compensation is owed to each passenger [P2]."
    llm = FakeLlm([ALLOCATION, bad, good])
    trips = run(settings, llm, FakeRetriever(two), two_outbound_cases())
    assert len(llm.prompts) == 3 and "previous answer was rejected" in llm.prompts[2]
    assert "(section 6(a)(3))" in explanation(trips, 1)


# ---------------------------------------------------------------- the prompt
def markers_named(prompt: str) -> list[str]:
    block = prompt.split("REQUIRED CITATIONS")[1].split("DATA")[0]
    return re.findall(r"\[P\d+\]", block)


@pytest.mark.parametrize("situation", SITUATIONS)
def test_the_prompt_names_exactly_the_required_sections_of_the_situation(situation):
    prompt = build_explain_prompt(situation, ALL)
    expected = [f"[P{NUMBER[s]}]" for s in required_sections(situation)]
    assert markers_named(prompt) == expected


def test_the_prompt_never_writes_a_section_number_and_stays_in_the_limit():
    for situation in SITUATIONS:
        block = build_explain_prompt(situation, ALL).split("REQUIRED CITATIONS")[1].split("DATA")[0]
        assert not re.search(r"6\(|3\(|section", block)
        assert len(markers_named(build_explain_prompt(situation, ALL))) <= MAX_CITATIONS


def test_the_prompt_leaves_out_a_required_section_that_was_not_given():
    only = [Passage("6(a)(2)", "refund or replacement"), Passage("6(c)", "no compensation")]
    assert markers_named(build_explain_prompt(OUTBOUND_OWED, only)) == ["[P1]"]
    assert "REQUIRED CITATIONS" not in build_explain_prompt(OUTBOUND_OWED, [Passage("12", "distances")])


def test_the_retry_has_a_hint_for_the_new_code():
    from app.explain import RETRY_HINTS

    assert "missing_section" in RETRY_HINTS and RETRY_HINTS["missing_section"].strip()
    assert set(RETRY_HINTS) == {c for c, _ in RULES}


def test_the_langfuse_vocabulary_is_derived_from_the_same_list():
    from app.evals.langfuse_scores import GUARD_CODES

    assert "missing_section" in GUARD_CODES
    assert {c for c, _ in RULES} <= GUARD_CODES
