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

# section id -> short title. Only sections the code already uses. 6(b) and 12 are not cited by a template yet.
SECTIONS: dict[str, str] = {
    "3(a)(4)": "Compensation per passenger (Schedule 1)",
    "3(b)(2)": "Refund or replacement flight after a cancellation",
    "6(b)": "Half compensation for a late replacement flight",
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


def template_text(situation: Situation) -> str:
    """The fixed rights text for a situation. Four sentences are fixed; three depend on the situation."""
    # 1. What the traveler may choose. On the return flight the refund is half the ticket (section 3(b)(2)).
    ticket = "a refund of your ticket" if situation.leg == "outbound" else "a refund of half of your ticket"
    choice = f"{ticket} or a replacement flight" if situation.has_alternatives else ticket
    parts = [
        "Your flight was cancelled by the airline.",
        f"Under the Aviation Services Law (Compensation and Assistance), 2012, you may choose {choice} "
        "(section 3(b)(2)).",
    ]
    # 2. Compensation. The amounts are in the facts block above this text, so none is written here.
    if situation.compensation_owed:
        parts.append(
            "You may also be owed compensation for each passenger, as listed above (Schedule 1, section 3(a)(4))."
        )
        if situation.has_alternatives:
            parts.append(
                "No compensation is owed if you were told early enough, or if the replacement flight leaves "
                "close enough to the original time (section 6(c))."
            )
        else:
            parts.append("No compensation is owed if you were told early enough (section 6(c)).")
    elif situation.has_alternatives:
        parts.append(
            "No compensation is owed here (section 6(c)): you were told early enough, or a replacement flight "
            "leaves close enough to the original time."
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
