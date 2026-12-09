"""The law facts for the explanation (PR 7.2): the sections we cite, the situation of a case, and the fixed template.

Pure code: no network, no clock, no settings, no model. The template is the FALLBACK: it is what a case gets when
there is no RAGFlow, no passages, or the model text was rejected twice. It has no amount, date, time or flight:
those are in the facts block of the notification, written by code (messages.py in trips-service).

The section numbers come from the mentor's law notes (Aviation Services Law (Compensation and Assistance), 2012).
The user checks the wording against the law.
"""

import re
from dataclasses import dataclass
from typing import Literal

from app.jobs import CaseInfo
from app.trips import AlternativePayload, Offer

# section id -> short title. 3(a)(4), 6(b) and 12 are not cited by a template; they are for the explanation.
# The letters (a)(b)(c) are the law's Hebrew letters (alef)(bet)(gimel): our 6(c) is 6(gimel).
SECTIONS: dict[str, str] = {
    "6(a)(2)": "Refund or replacement flight, by the passenger's choice",
    "6(a)(3)": "Compensation for a cancelled flight (Schedule 1)",
    "3(a)(4)": "Compensation per passenger (Schedule 1)",
    "3(b)(2)": "Round-trip ticket: refund of all of it for the outbound flight, half of it for the return flight",
    "6(b)": "Half compensation when the accepted replacement lands only a little later",
    "6(c)": "No compensation when notice was early or the replacement is close in time",
    "12": "How distances are measured",
}


@dataclass(frozen=True)
class Passage:
    """One law passage: the section id (like "6(c)") and its text. The text goes to the model, never to the traveler."""

    section_id: str
    text: str


@dataclass(frozen=True)
class Situation:
    """What decides the rights text of a case. Two cases with the same Situation get the same text, so one
    explanation can serve both: at most 2 x 2 x 2 = 8 situations."""

    leg: Literal["outbound", "return"]
    has_alternatives: bool
    compensation_owed: bool


def situation_of(case: CaseInfo, offers: list[Offer]) -> Situation:
    """The situation of a case from its final offers. compensation_owed is True when ANY offer (an alternative
    or the refund) has a compensation above 0, so a case with one exempt and one non-exempt alternative is True."""
    return Situation(
        leg=case.leg,
        has_alternatives=any(isinstance(offer, AlternativePayload) for offer in offers),
        compensation_owed=any(offer.compensation_amount > 0 for offer in offers),
    )


def required_sections(situation: Situation) -> tuple[str, ...]:
    """The sections a model text must cite in this situation. ONE table for the guardrail, the prompt and the evals."""
    sections = ["6(a)(2)"]  # the choice between a refund and a replacement flight: every template cites it
    sections.append("6(a)(3)" if situation.compensation_owed else "6(c)")  # who is owed, or why nobody is
    if situation.leg == "return":
        sections.append("3(b)(2)")  # the refund of the return flight is reduced
    return tuple(sections)


def required_passage_numbers(situation: Situation, passages: list[Passage]) -> list[int]:
    """The numbers ([P1], [P2]...) of the passages that carry a required section, in the order of required_sections.
    A required section that the law search did not return is left out: nobody can cite a passage that is not there."""
    given = {passage.section_id: number for number, passage in reversed(list(enumerate(passages, start=1)))}
    return [given[section] for section in required_sections(situation) if section in given]


def template_text(situation: Situation) -> str:
    """The fixed rights text for a situation. Four sentences are fixed; three depend on the situation."""
    # 1. What the traveler may choose (section 6(a)(2)). On the return flight of a round-trip ticket the refund is
    # half of the ticket (section 3(b)(2)); that is said in its own sentence.
    if situation.leg == "outbound":
        ticket = "a refund of your ticket"
    else:
        ticket = "a refund"
    choice = f"{ticket} or a replacement flight" if situation.has_alternatives else ticket
    parts = [
        "Your flight was cancelled by the airline.",
        f"Under the Aviation Services Law (Compensation and Assistance), 2012, you may choose {choice} "
        "(section 6(a)(2)).",
    ]
    if situation.leg == "return":
        parts.append(
            "Because the cancelled flight is the return flight of a round-trip ticket, the refund is half of the "
            "ticket price (section 3(b)(2))."
        )
    # 2. Compensation. The amounts are in the facts block above this text, so none is written here.
    if situation.compensation_owed:
        parts.append(
            "You are also entitled to compensation wherever a sum is listed above (section 6(a)(3), Schedule 1)."
        )
        if situation.has_alternatives:
            parts.append(
                "No compensation is owed if you were told early enough, or if the replacement flight leaves and "
                "lands close enough to the original times (section 6(c))."
            )
        else:
            parts.append("No compensation is owed if you were told early enough (section 6(c)).")
    elif situation.has_alternatives:
        parts.append(
            "No compensation is owed here (section 6(c)): you were told early enough, or a replacement flight "
            "leaves and lands close enough to the original times."
        )
    else:
        parts.append("No compensation is owed here (section 6(c)): you were told early enough.")
    parts.append("The amounts and flights in this message were calculated by Issta's system from your booking.")
    return "About your rights\n" + " ".join(parts)


MARKER = re.compile(r"\[P(\d+)\]")


def render_citations(text: str, passages: list[Passage]) -> str:
    """Turns each marker [P1], [P2]... into "(section X)" using the section id of the passage with that number
    (counted from 1). A marker with no passage raises ValueError: the model may not invent a source."""

    def fill(found: re.Match) -> str:
        number = int(found.group(1))
        if not 1 <= number <= len(passages):
            raise ValueError("citation of a passage that was not given")
        return f"(section {passages[number - 1].section_id})"

    return MARKER.sub(fill, text)
