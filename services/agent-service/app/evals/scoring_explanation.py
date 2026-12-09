"""The Q2 scores of the evals (18.2): "is the law explanation correct?"

Pure code: no network, no model, no clock, no settings. It scores the FINAL text the traveler sees: the model's
text when the guardrail accepted it, else the fixed template of app/law.py.

Why this exists: the guardrail (explain_guardrail.py) checks the SHAPE of a model text (no digits, no amounts, at
least one citation...). It does not check that the text is right for the situation. A text that cites only 6(c)
while compensation is owed passes the guardrail today. These checks look at the meaning, with two plain tables:

  REQUIRED_SECTIONS[situation]   the sections the text must cite
  FORBIDDEN_PHRASES[situation]   phrases that are wrong for that situation

Both are derived from app/law.py (the sections, the templates, the Situation) and from the law passages of
app/rules/law_passages.json. Nothing here is new law. These checks find what is clearly wrong; they cannot prove
that a text is legally right. The wording of the passages against the real law stays a human check.
"""

import itertools
import re
from dataclasses import dataclass

from app.law import SECTIONS, Passage, Situation, template_text

# The code adds this heading to a model text and the templates start with it (job_graph.py HEADING): it is not
# part of what the model wrote, so the checks do not look at it.
HEADING = "About your rights"
# A citation in a FINAL text looks like "(section 6(a)(3), Schedule 1)": render_citations() writes it.
CITED = re.compile(r"section ([0-9]{1,2}(?:\([a-z0-9]{1,2}\)){0,3})")

# The same 8 situations as the tests of app/law.py: leg x replacement flights offered x compensation owed.
SITUATIONS = [
    Situation(leg, alternatives, owed)
    for leg, alternatives, owed in itertools.product(("outbound", "return"), (True, False), (True, False))
]

# ---------------------------------------------------------------------------------------- what is wrong, by label
# Phrases are lowercase; the text is lowercased and its white space is made single spaces before it is searched.
# A phrase is a plain piece of text, never a pattern. They are strict on purpose: a harmless sentence that uses
# one of them is counted as wrong, and the report shows which phrase it was.
#
# Closed project decision: a handling fee is never taken out of a refund after an airline cancellation.
WRONG_ALWAYS = ("handling fee", "administrative fee", "deducted", "deduction")
# No replacement flight is offered (has_alternatives is False): the text must talk about the refund only.
# The template test of app/law.py uses the same word.
WRONG_WITHOUT_FLIGHTS = ("replacement flight", "alternative flight", "another flight", "new flight", "rebook")
# Compensation IS owed (a sum is listed): do not weaken it, do not deny it (prompt rule 6 of explain.py).
WRONG_WHEN_OWED = (
    "may be entitled", "might be entitled", "could be entitled", "may be owed", "might be owed",
    "you are not entitled", "no compensation is owed here", "no compensation will be paid",
)
# Compensation is NOT owed (no sum is listed): do not promise it.
WRONG_WHEN_NOT_OWED = (
    "you are entitled to compensation", "you are also entitled to compensation", "you will receive compensation",
    "compensation is owed to you", "you will be paid compensation",
)
# Section 3(b)(2): the outbound flight gives back the whole ticket, the return flight only a reduced part.
WRONG_ON_RETURN = ("full refund", "refund of your ticket", "refund of the whole", "whole ticket", "entire ticket")
WRONG_ON_OUTBOUND = ("half of the ticket", "half the ticket", "half of your ticket", "reduced refund", "only a reduced part")


def _required(situation: Situation) -> tuple[str, ...]:
    sections = ["6(a)(2)"]  # the choice between a refund and a replacement flight: every template cites it
    sections.append("6(a)(3)" if situation.compensation_owed else "6(c)")  # who is owed, or why nobody is
    if situation.leg == "return":
        sections.append("3(b)(2)")  # the refund of the return flight is reduced
    return tuple(sections)


def _forbidden(situation: Situation) -> tuple[str, ...]:
    phrases = list(WRONG_ALWAYS)
    if not situation.has_alternatives:
        phrases += WRONG_WITHOUT_FLIGHTS
    phrases += WRONG_WHEN_OWED if situation.compensation_owed else WRONG_WHEN_NOT_OWED
    phrases += WRONG_ON_RETURN if situation.leg == "return" else WRONG_ON_OUTBOUND
    return tuple(phrases)


# The two tables: one row per situation, filled from the rules above so that each row can be read and checked.
REQUIRED_SECTIONS: dict[Situation, tuple[str, ...]] = {s: _required(s) for s in SITUATIONS}
FORBIDDEN_PHRASES: dict[Situation, tuple[str, ...]] = {s: _forbidden(s) for s in SITUATIONS}


# ---------------------------------------------------------------------------------------------- the checks
def cited_sections(text: str) -> list[str]:
    """The sections a FINAL text cites, in order, each once."""
    return list(dict.fromkeys(CITED.findall(text)))


def _plain(text: str) -> str:
    """The text without its heading, in lowercase, with every run of white space made one space."""
    body = text.strip().removeprefix(HEADING).strip()
    return " ".join(body.lower().split())


def explanation_problems(situation: Situation, text: str, passages: list[Passage] | None = None) -> list[str]:
    """What is wrong with a final text, as fixed codes (empty when it is right):
      missing_section:X            a required section is not cited
      unknown_section:X            a cited section is not in the law table (SECTIONS)
      section_not_given:X          a cited section was not among the passages (only when passages are given: a
                                   model text may cite only what it was given; a template needs no passages)
      forbidden_phrase:PHRASE      a phrase of FORBIDDEN_PHRASES[situation] is in the text
    The codes hold section ids and phrases of our own tables, never a piece of the traveler's text."""
    cited = cited_sections(text)
    problems = [f"missing_section:{s}" for s in REQUIRED_SECTIONS[situation] if s not in cited]
    problems += [f"unknown_section:{s}" for s in cited if s not in SECTIONS]
    if passages is not None:
        given = {p.section_id for p in passages}
        problems += [f"section_not_given:{s}" for s in cited if s in SECTIONS and s not in given]
    plain = _plain(text)
    problems += [f"forbidden_phrase:{p}" for p in FORBIDDEN_PHRASES[situation] if p in plain]
    return problems


def template_correct(situation: Situation) -> bool:
    """True when the fixed template of this situation passes the same checks as a model text."""
    return not explanation_problems(situation, template_text(situation))


@dataclass(frozen=True)
class ExplanationScore:
    from_model: int  # 1: the final text is the model's, 0: it is the template
    final_correct: int  # 1: no problem found in the final text
    retrieval_complete: int  # 1: every required section was among the passages (0: the search missed one)
    problems: tuple[str, ...]  # the codes of explanation_problems(), for the report

    def as_scores(self) -> dict[str, int]:
        """The numbers only, for the runner and for Langfuse."""
        return {
            "final_correct": self.final_correct,
            "from_model": self.from_model,
            "retrieval_complete": self.retrieval_complete,
        }


def score_explanation(situation: Situation, passages: list[Passage], text_or_none: str | None) -> ExplanationScore:
    """Scores the FINAL text of one situation. text_or_none is the model text the guardrail accepted (with its
    markers already turned into "(section X)"), or None when the model text was rejected or there was none:
    then the template is what the traveler sees, and it is scored."""
    from_model = text_or_none is not None
    problems = explanation_problems(
        situation, text_or_none if from_model else template_text(situation), passages if from_model else None
    )
    given = {p.section_id for p in passages}
    return ExplanationScore(
        from_model=int(from_model),
        final_correct=int(not problems),
        retrieval_complete=int(all(s in given for s in REQUIRED_SECTIONS[situation])),
        problems=tuple(problems),
    )


# --------------------------------------------------------------------------------- the scores of a real run
@dataclass(frozen=True)
class ExplanationRun:
    """What one real (or scripted) run recorded for one situation."""

    situation: Situation
    passages: list[Passage]
    first_code: str | None  # the guardrail code of the FIRST model answer; None when it was accepted
    model_text: str | None  # the final model text (markers turned into sections), or None: the template was used


def score_run(run: ExplanationRun) -> ExplanationScore:
    return score_explanation(run.situation, run.passages, run.model_text)


def _share(hits: int, total: int) -> float | None:
    return None if total == 0 else hits / total


def guard_first_pass(runs: list[ExplanationRun]) -> float | None:
    """The share of runs whose first model answer the guardrail accepted. None for no runs."""
    return _share(sum(1 for r in runs if r.first_code is None), len(runs))


def model_correct(runs: list[ExplanationRun]) -> float | None:
    """Among the runs whose final text is the model's: the share that is also right for the situation. This is
    what the guardrail alone does not tell. None when no run has a model text."""
    scores = [score_run(r) for r in runs if r.model_text is not None]
    return _share(sum(s.final_correct for s in scores), len(scores))


def final_correct_rate(runs: list[ExplanationRun]) -> float | None:
    """The share of runs whose FINAL text (model or template) is right: what travelers actually get."""
    return _share(sum(score_run(r).final_correct for r in runs), len(runs))


def model_used_rate(runs: list[ExplanationRun]) -> float | None:
    """The share of runs whose final text is the model's (the rest fell back to the template)."""
    return _share(sum(1 for r in runs if r.model_text is not None), len(runs))
