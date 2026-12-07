"""Tests of app/law.py: the law facts, the Situation, and the fixed template. Pure code, no network."""

import itertools
import re
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.jobs import CaseInfo
from app.law import SECTIONS, Passage, Situation, render_citations, situation_of, template_text
from app.trips import AlternativePayload, RefundPayload

WHEN = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
ALL_SITUATIONS = [
    Situation(leg, alternatives, owed)
    for leg, alternatives, owed in itertools.product(("outbound", "return"), (True, False), (True, False))
]

# The text approved by the user for outbound + alternatives + compensation owed: it must not change by accident.
APPROVED_TEXT = (
    "About your rights\n"
    "Your flight was cancelled by the airline. Under the Aviation Services Law (Compensation and Assistance), 2012, "
    "you may choose a refund of your ticket or a replacement flight (section 6(a)(2)). "
    "You are also entitled to compensation wherever a sum is listed above (section 6(a)(3), Schedule 1). "
    "No compensation is owed if you were told early enough, or if the replacement flight leaves and lands close "
    "enough to the original times (section 6(c)). "
    "The amounts and flights in this message were calculated by Issta's system from your booking."
)


def case(leg="outbound") -> CaseInfo:
    return CaseInfo(case_id=1, status="OPEN", booking_id=1, passenger_count=2, package_price="500.00", leg=leg)


def alternative(compensation: str, hold_id=1) -> AlternativePayload:
    return AlternativePayload(
        flight_number=f"6H{hold_id}", direction="D", airport_code="ATH", scheduled_time=WHEN, hold_id=hold_id,
        compensation_amount=Decimal(compensation), expires_at=WHEN,
    )


def refund(compensation: str) -> RefundPayload:
    return RefundPayload(refund_amount=Decimal("1000.00"), compensation_amount=Decimal(compensation))


# ---------------------------------------------------------------- the templates
def test_there_are_eight_situations_and_eight_distinct_texts():
    texts = {template_text(s) for s in ALL_SITUATIONS}
    assert len(ALL_SITUATIONS) == 8
    assert len(texts) == 8
    assert all(t.strip() for t in texts)


def test_the_approved_text_is_used_exactly():
    assert template_text(Situation("outbound", True, True)) == APPROVED_TEXT


@pytest.mark.parametrize("situation", ALL_SITUATIONS)
def test_every_template_is_under_the_length_limit(situation):
    assert len(template_text(situation)) < 1500


@pytest.mark.parametrize("situation", ALL_SITUATIONS)
def test_every_cited_section_is_in_the_table(situation):
    cited = re.findall(r"section (\d+(?:\([a-z0-9]+\))*)", template_text(situation))
    assert cited  # a template without a section would break the spec line "template with law sections"
    assert all(section in SECTIONS for section in cited)


@pytest.mark.parametrize("situation", ALL_SITUATIONS)
def test_a_template_has_no_amount_date_time_or_flight(situation):
    # The only digits allowed are in the law's own numbers: the year, the schedule and the section ids.
    text = template_text(situation)
    for allowed in (r"section \d+(?:\([a-z0-9]+\))*", r"Schedule 1", r"2012"):
        text = re.sub(allowed, "", text)
    assert not re.search(r"\d", text)
    assert not re.search(r"NIS|₪|\$|%", text)


HALF_SENTENCE = (
    "Because the cancelled flight is the return flight of a round-trip ticket, the refund is half of the "
    "ticket price (section 3(b)(2))."
)


def test_the_return_flight_has_the_half_refund_sentence_and_the_outbound_flight_has_not():
    for alternatives, owed in itertools.product((True, False), (True, False)):
        assert HALF_SENTENCE in template_text(Situation("return", alternatives, owed))
        assert "3(b)(2)" not in template_text(Situation("outbound", alternatives, owed))


def test_the_choice_cites_6a2_and_the_compensation_cites_6a3():
    owed = template_text(Situation("outbound", True, True))
    assert "replacement flight (section 6(a)(2))" in owed
    assert "(section 6(a)(3), Schedule 1)" in owed
    assert "3(a)(4)" not in owed


def test_the_return_choice_has_no_whole_ticket_wording():
    assert "a refund or a replacement flight (section 6(a)(2))" in template_text(Situation("return", True, True))
    assert "a refund (section 6(a)(2))" in template_text(Situation("return", False, True))
    assert "refund of your ticket" not in template_text(Situation("return", True, True))


def test_no_alternatives_leaves_out_the_replacement_flight():
    assert "replacement flight" not in template_text(Situation("outbound", False, False))
    assert "replacement flight" not in template_text(Situation("outbound", False, True))


def test_no_compensation_owed_says_so():
    assert "No compensation is owed here" in template_text(Situation("outbound", True, False))
    assert "No compensation is owed here" not in template_text(Situation("outbound", True, True))
    assert (
        "No compensation is owed here (section 6(c)): you were told early enough, or a replacement flight leaves "
        "and lands close enough to the original times."
    ) in template_text(Situation("outbound", True, False))


# ---------------------------------------------------------------- situation_of
def test_alternative_and_refund_with_compensation():
    s = situation_of(case(), [alternative("600.00"), refund("600.00")])
    assert s == Situation("outbound", True, True)


def test_refund_only_with_compensation():
    assert situation_of(case(), [refund("600.00")]) == Situation("outbound", False, True)


def test_nothing_owed_anywhere():
    s = situation_of(case(), [alternative("0.00"), refund("0.00")])
    assert s == Situation("outbound", True, False)


def test_one_exempt_and_one_not_exempt_alternative_is_owed():
    # ANY offer with a compensation above 0 makes it True, even if the other alternative is exempt.
    s = situation_of(case(), [alternative("0.00", 1), alternative("600.00", 2), refund("0.00")])
    assert s.compensation_owed is True


def test_the_leg_comes_from_the_case():
    assert situation_of(case("return"), [refund("0.00")]) == Situation("return", False, False)


# ---------------------------------------------------------------- render_citations
def test_a_known_marker_is_filled_with_its_section():
    passages = [Passage("6(c)", "text one"), Passage("3(b)(2)", "text two")]
    assert render_citations("No pay [P1] but refund [P2].", passages) == (
        "No pay (section 6(c)) but refund (section 3(b)(2))."
    )


def test_the_same_marker_can_be_used_twice():
    assert render_citations("a [P1] b [P1]", [Passage("6(c)", "x")]) == "a (section 6(c)) b (section 6(c))"


def test_an_unknown_marker_is_refused():
    with pytest.raises(ValueError):
        render_citations("see [P3]", [Passage("6(c)", "x")])


def test_marker_zero_is_refused():
    with pytest.raises(ValueError):
        render_citations("see [P0]", [Passage("6(c)", "x")])


def test_text_without_markers_is_returned_unchanged():
    assert render_citations("plain text", []) == "plain text"


def test_a_passage_is_frozen():
    with pytest.raises(Exception):
        Passage("6(c)", "x").text = "y"
