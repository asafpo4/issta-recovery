"""The guardrail of the explanation (PR 7.4): code checks on the text the model wrote. Pure code: no model, no
network, no settings, no clock. Nothing calls it yet (7.7 does).

The model may write plain sentences about the rights, and cite a law passage with a marker [P1], [P2]...
It may NOT write an amount, a date, a time, a flight, a link, or a section number: those come only from code
(the facts block, and render_citations below). So the rules are strict, and a good text that is rejected costs
only a fixed template, never a wrong message.

RULES is a list of (code, check). check(view) is True when the text must be REJECTED. The first rule that fails
gives the code, so the order is part of the behavior (cheap rules first, citations before markup, so that [P9]
is reported as unknown_citation and not as a digit or as markup).
"""

import re
from dataclasses import dataclass

from app.law import Passage, Situation, render_citations, required_passage_numbers

MIN_CHARS = 60
MAX_CHARS = 700
MAX_SENTENCES = 6
MAX_CITATIONS = 3

MARKER_LIKE = re.compile(r"\[P(\d*)\]")  # anything that looks like a marker, valid or not
SENTENCE_END = re.compile(r"[.!?]+(?:\s|$)")
MONTHS = "January|February|March|April|June|July|August|September|October|November|December"  # no "May": a verb


@dataclass(frozen=True)
class GuardResult:
    """ok: the text passed. code: the first rule that failed (None when ok). text: the FINAL text (markers
    replaced by "(section X)") when ok, and "" when not."""

    ok: bool
    code: str | None
    text: str


@dataclass(frozen=True)
class View:
    """The text as the rules see it."""

    raw: str  # the model text, stripped
    plain: str  # raw without the VALID markers: what the text rules look at
    markers: list[str]  # the digits of every marker-like token in raw, in order ("" for [P])
    passages: int  # how many passages were given
    needed: tuple[int, ...] = ()  # the numbers of the passages the text must cite (empty: no check, see missing_section)


def words(pattern: str, flags: int = re.IGNORECASE) -> re.Pattern:
    return re.compile(rf"\b(?:{pattern})\b", flags)


# "one", "first", "second" and "both" are normal English and stay allowed. A hyphenated number such as
# "twenty-one" is caught by its first word: \b matches at the hyphen. The law's own numbers (14, 21, 45 days)
# are digits in the law, so they are number words here too.
NUMBER_WORD = words(
    "zero|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen"
    "|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|billion"
    "|half|double|twice|triple|quarter|dozen"
)
WEEKDAY_WORD = words("monday|tuesday|wednesday|thursday|friday|saturday|sunday|today|tomorrow|tonight|yesterday")
MONTH_WORD = words(MONTHS, flags=0)  # capital letter only
TIME_WORD = words("noon|midnight|o'clock")
MONEY_WORD = words("NIS|shekels?|dollars?|euros?|percent")
MONEY_CHAR = re.compile(r"[$%₪€£]")
LINK = re.compile(r"http|www|@|\.(?:com|il)\b", re.IGNORECASE)
COMMITMENT_WORD = words("guarantee[sd]?|promise[sd]?|certainly|definitely")
META = re.compile(r"</?data>|\bas an ai\b|\bignor(?:e|es|ed|ing)\b|\binstructions?\b", re.IGNORECASE)
MARKUP = re.compile(r"[<>{}\[\]`\n\r\t]|\bX{3,}\b|__")  # characters, and placeholders like XXX or __


def is_valid_marker(digits: str, passages: int) -> bool:
    # One spelling only: no zero, no leading zero, no empty number. [P01] is unknown, not a second way to write [P1].
    return digits.isdigit() and not digits.startswith("0") and 1 <= int(digits) <= passages


def make_view(text: str, passages: int, needed: tuple[int, ...] = ()) -> View:
    raw = text.strip()
    plain = MARKER_LIKE.sub(lambda m: "" if is_valid_marker(m.group(1), passages) else m.group(0), raw).strip()
    return View(raw, plain, [m.group(1) for m in MARKER_LIKE.finditer(raw)], passages, needed)


def has_outside_ascii(view: View) -> bool:
    # A newline or a tab is not "outside": it is markup, so the text is one paragraph.
    return any(not (" " <= c <= "~") and c not in "\n\r\t" for c in view.raw)


def too_long(view: View) -> bool:
    return len(view.plain) > MAX_CHARS or len(SENTENCE_END.findall(view.plain)) > MAX_SENTENCES


def unknown_citation(view: View) -> bool:
    return any(not is_valid_marker(digits, view.passages) for digits in view.markers)


def missing_section(view: View) -> bool:
    # Runs last, when every marker is valid. The guardrail used to need ONE citation, not the right ones (18.8d).
    cited = {int(digits) for digits in view.markers}
    return any(number not in cited for number in view.needed)


RULES = [
    ("empty", lambda v: not v.plain),
    ("too_short", lambda v: len(v.plain) < MIN_CHARS),
    ("too_long", too_long),
    ("non_english", has_outside_ascii),
    ("unknown_citation", unknown_citation),
    ("no_citation", lambda v: v.passages > 0 and not v.markers),
    ("too_many_citations", lambda v: len(v.markers) > MAX_CITATIONS),
    ("digit", lambda v: re.search(r"[0-9]", v.plain) is not None),
    ("number_word", lambda v: NUMBER_WORD.search(v.plain) is not None),
    ("date_word", lambda v: WEEKDAY_WORD.search(v.plain) is not None or MONTH_WORD.search(v.plain) is not None),
    ("time_word", lambda v: TIME_WORD.search(v.plain) is not None),
    ("money_word", lambda v: MONEY_WORD.search(v.plain) is not None or MONEY_CHAR.search(v.plain) is not None),
    ("link_or_email", lambda v: LINK.search(v.plain) is not None),
    ("commitment_word", lambda v: COMMITMENT_WORD.search(v.plain) is not None),
    ("meta_text", lambda v: META.search(v.plain) is not None),
    ("markup", lambda v: MARKUP.search(v.plain) is not None),
    ("missing_section", missing_section),
]


def check_explanation(text: str, passages: list[Passage], situation: Situation | None = None) -> GuardResult:
    """The first failing rule gives the code. On success the text is the model text with each marker replaced
    by "(section X)", taken from the passage with that number. With a situation, the text must also cite every
    required section of it (law.required_sections) that is among the passages; without one that check is skipped."""
    needed = () if situation is None else tuple(required_passage_numbers(situation, passages))
    view = make_view(text, len(passages), needed)
    for code, rejects in RULES:
        if rejects(view):
            return GuardResult(ok=False, code=code, text="")
    return GuardResult(ok=True, code=None, text=render_citations(view.raw, passages))
