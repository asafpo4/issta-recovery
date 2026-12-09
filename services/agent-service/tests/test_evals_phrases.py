"""18.8e: the phrase tables of scoring_explanation.py were too strict. Short synthetic sentences only (never a full
model text). No model, no network."""

import pytest

from app.evals.scoring_explanation import (FORBIDDEN_PHRASES, SITUATIONS, WRONG_ON_RETURN, WRONG_WHEN_NOT_OWED,
                                           explanation_problems)
from app.explain import build_explain_prompt
from app.law import Passage, Situation

NO_FLIGHTS = Situation("return", False, False)
FLIGHTS = Situation("return", True, False)
OWED_NO_FLIGHTS = Situation("outbound", False, True)


def forbidden(situation, sentence) -> list[str]:
    return [p for p in explanation_problems(situation, sentence) if p.startswith("forbidden_phrase")]


# ---------------------------------------------------------------- a) negated mention of a flight
@pytest.mark.parametrize("sentence", [
    "You can ask for a refund, as no replacement flight is offered.",
    "No replacement flight is offered in this case.",
    "There is no alternative flight to choose from.",
    "Since no other flight is offered you can ask for a refund.",
    "No new flight is available, so the refund is the way forward.",
    "As no replacement flight is offered you can ask for a refund.",
    "No replacement flight was offered in this case.",
    "No alternative flights are available.",
])
def test_a_negated_mention_passes_when_no_flight_is_offered(sentence):
    assert forbidden(OWED_NO_FLIGHTS, sentence) == []


@pytest.mark.parametrize("sentence", [
    "You are entitled to choose between a refund or a replacement flight when a flight is cancelled.",
    "You are entitled to a refund and to a replacement flight, as you choose.",
    "You may take another flight if you prefer.",
    "You can rebook on a new flight.",
    "You may choose an alternative flight.",
])
def test_an_affirmative_offer_is_flagged_when_no_flight_is_offered(sentence):
    assert forbidden(OWED_NO_FLIGHTS, sentence) != []


def test_a_confusing_text_is_still_flagged_the_affirmative_part_stays():
    # E8 run 4: the first sentence offers a flight, the second says none is offered. Confusing, so it is flagged.
    sentence = "You are entitled to choose a replacement flight, but no replacement flight is offered in this case."
    assert forbidden(OWED_NO_FLIGHTS, sentence) == ["forbidden_phrase:replacement flight"]


@pytest.mark.parametrize("sentence, phrase", [
    ("No replacement flight is offered and you can choose a new flight instead.", "new flight"),
    ("No replacement flight is offered and you may rebook.", "rebook"),
    ("No replacement flight is offered and you may choose a replacement flight.", "replacement flight"),
    ("You may choose a refund or a replacement flight, but no replacement flight is offered.", "replacement flight"),
])
def test_only_the_negated_phrase_is_removed_an_affirmative_tail_is_flagged(sentence, phrase):
    assert forbidden(OWED_NO_FLIGHTS, sentence) == [f"forbidden_phrase:{phrase}"]


def test_the_word_boundary_is_kept():
    assert forbidden(OWED_NO_FLIGHTS, "You may choose a replacement flight, as you know of no replacement flights.") != []
    assert forbidden(OWED_NO_FLIGHTS, "A casino replacement flight is offered.") != []


def test_the_negation_does_not_hide_a_second_affirmative_offer():
    assert forbidden(OWED_NO_FLIGHTS, "No replacement flight is offered. You may pick a replacement flight.") != []
    assert forbidden(OWED_NO_FLIGHTS, "No replacement flight is offered; you may rebook.") != []


def test_with_flights_offered_nothing_about_flights_is_flagged():
    assert forbidden(FLIGHTS, "You may choose a refund or a replacement flight, as you prefer.") == []


# ---------------------------------------------------------------- b) the return leg
def test_the_bare_phrases_whole_ticket_and_entire_ticket_are_gone_from_the_return_table():
    assert "whole ticket" not in WRONG_ON_RETURN and "entire ticket" not in WRONG_ON_RETURN
    assert "whole ticket" not in FORBIDDEN_PHRASES[NO_FLIGHTS] and "entire ticket" not in FORBIDDEN_PHRASES[NO_FLIGHTS]


def test_the_correct_return_sentence_passes():
    sentence = "For the return flight you get a reduced part of the amount paid for the whole ticket."
    assert forbidden(NO_FLIGHTS, sentence) == []
    assert forbidden(NO_FLIGHTS, sentence.replace("whole", "entire")) == []


@pytest.mark.parametrize("sentence", [
    "You get a full refund.",
    "You get a full refund of the ticket.",
    "You get a refund of the whole ticket.",
    "You get a refund of the whole amount.",
])
def test_a_claim_of_a_full_refund_on_the_return_leg_is_still_flagged(sentence):
    assert forbidden(NO_FLIGHTS, sentence) != []


# ---------------------------------------------------------------- c) compensation not owed
def test_the_new_phrase_is_flagged_only_when_no_compensation_is_owed():
    sentence = "You have the right to a refund and to compensation wherever a sum is listed above."
    assert "compensation wherever a sum is listed" in WRONG_WHEN_NOT_OWED
    assert forbidden(NO_FLIGHTS, sentence) == ["forbidden_phrase:compensation wherever a sum is listed"]
    assert forbidden(Situation("return", False, True), sentence) == []  # that is what the owed case should say


# ---------------------------------------------------------------- the other phrases are untouched
def test_the_old_phrases_are_still_flagged():
    assert forbidden(NO_FLIGHTS, "A handling fee is deducted.") != []
    assert forbidden(Situation("outbound", True, True), "You are not entitled to compensation.") != []


# ---------------------------------------------------------------- Part 2: the prompt
PASSAGES = [Passage("6(a)(2)", "refund or replacement"), Passage("6(c)", "no compensation")]
RULE_SIX_NO_FLIGHTS = ('"replacement_flights_offered: no" means no replacement flight is offered: explain the refund '
                       "and do not talk about choosing a flight.")


@pytest.mark.parametrize("situation", SITUATIONS)
def test_the_prompt_of_every_situation_already_says_what_to_do_without_flights(situation):
    prompt = build_explain_prompt(situation, PASSAGES)
    assert RULE_SIX_NO_FLIGHTS in prompt  # the same rule in all 8: the labels decide, nothing is added per situation
    assert "Say so plainly" not in prompt  # 18.8e added no line: the rule above already says it
    assert f"replacement_flights_offered: {'yes' if situation.has_alternatives else 'no'}" in prompt
