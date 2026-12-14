"""PR 19, slice 1b-2: the Hebrew rights block, built from the situation (a fixed text, never the stored one).

The English entries of the table are checked against agent-service's law.template_text (read from its file, no import
of the other service). The expected sections are written by hand below and must equal law.required_sections.
"""

import importlib.util
import re
from datetime import datetime, timezone
from itertools import product
from pathlib import Path

import pytest

from app.feed import DELAY_5H
from app.messages import DELAY_5H_RIGHTS, KEEP_FLIGHT
from app.texts import TEXTS, Situation, rights_text, t
from tests.helpers import add_offered_case, strip_logo
from tests.test_pages import alt, api  # noqa: F401  (the page tests' client fixture and alternative builder)

LAW_FILE = Path(__file__).resolve().parents[2] / "agent-service" / "app" / "law.py"
SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "preview_ui.py"
MARKER = "Stored explanation marker: model text in English, 5c1d9e."
HEADING = "הזכויות שלך לפי החוק"

SITUATIONS = [Situation(leg, alts, owed) for leg, alts, owed in product(("outbound", "return"), (True, False), (True, False))]

# Written by hand: the sections a text must cite. (leg, compensation owed) -> sections. It must equal law.required_sections.
EXPECTED = {
    ("outbound", True): ["6(a)(2)", "6(a)(3)"],
    ("outbound", False): ["6(a)(2)", "6(c)"],
    ("return", True): ["6(a)(2)", "6(a)(3)", "3(b)(2)"],
    ("return", False): ["6(a)(2)", "6(c)", "3(b)(2)"],
}
LETTERS = {"a": "א", "b": "ב", "c": "ג"}  # the letters of the Hebrew law: our 6(c) is 6(gimel)


def he_section(section: str) -> str:
    return re.sub(r"\(([abc])\)", lambda m: f"({LETTERS[m.group(1)]})", section)


def english_sections(text: str) -> set[str]:
    return set(re.findall(r"section (\d+(?:\([a-z0-9]+\))*)", text))


def hebrew_sections(text: str) -> set[str]:
    back = {v: k for k, v in LETTERS.items()}
    found = re.findall(r"סעיף (\d+(?:\([א-ת0-9]+\))*)", text)
    return {re.sub(r"\(([א-ג])\)", lambda m: f"({back[m.group(1)]})", s) for s in found}


@pytest.fixture(scope="module")
def law():
    # law.py imports the agent's own modules; the two names it needs are stubbed, the rest is pure code.
    source = LAW_FILE.read_text(encoding="utf-8")
    source = source.replace("from app.jobs import CaseInfo", "CaseInfo = object")
    source = source.replace("from app.trips import AlternativePayload, Offer", "AlternativePayload = Offer = object")
    namespace = {"__name__": "law_for_the_tests"}
    exec(compile(source, str(LAW_FILE), "exec"), namespace)
    return namespace


# ---------- the situations ----------


def test_the_hand_written_sections_equal_the_law_required_sections(law):
    for situation in SITUATIONS:
        law_situation = law["Situation"](situation.leg, situation.has_alternatives, situation.compensation_owed)
        assert EXPECTED[(situation.leg, situation.compensation_owed)] == list(law["required_sections"](law_situation))


def test_the_english_entries_build_exactly_the_law_template_text(law):
    for situation in SITUATIONS:
        law_situation = law["Situation"](situation.leg, situation.has_alternatives, situation.compensation_owed)
        assert rights_text("en", situation) == law["template_text"](law_situation), situation


@pytest.mark.parametrize("situation", SITUATIONS)
def test_the_hebrew_text_cites_every_required_section_and_no_other(situation, law):
    text = rights_text("he", situation)
    for section in EXPECTED[(situation.leg, situation.compensation_owed)]:
        assert he_section(section) in text, section
    law_situation = law["Situation"](situation.leg, situation.has_alternatives, situation.compensation_owed)
    # The same sections as the English template cites (it also cites 6(c) next to 6(a)(3)): nothing added, nothing lost.
    assert hebrew_sections(text) == english_sections(law["template_text"](law_situation))


@pytest.mark.parametrize("situation", SITUATIONS)
def test_the_hebrew_text_ends_with_the_calculated_by_issta_sentence(situation):
    assert rights_text("he", situation).endswith(t("rights.calculated", "he"))


def test_the_delay_text_is_the_english_one_in_english_and_cites_7a_and_7b_in_hebrew():
    assert rights_text("en", delayed=True) == "\n".join([*DELAY_5H_RIGHTS, KEEP_FLIGHT])
    text = rights_text("he", delayed=True)
    assert "סעיף 7(א)" in text and "סעיף 7(ב)" in text
    assert text.endswith(t("keep_flight", "he"))


def test_every_rights_sentence_of_the_table_is_flagged_for_review():
    keys = [key for key in TEXTS if key.startswith("rights.")]
    assert len(keys) >= 15
    for key in keys:
        assert TEXTS[key].review, key
    assert TEXTS["keep_flight"].review and TEXTS["half_note"].review


def test_the_buttons_are_actions_and_not_titles():
    assert t("offers.choose_flight", "he") == "בחירת הטיסה הזו"
    assert t("offers.choose_refund", "he") == "בחירת ההחזר"


# ---------- the page ----------


def set_up(db, situation: Situation, explanation=MARKER):
    owed = "1530.00" if situation.compensation_owed else "0.00"
    alternatives = (alt("6H900", comp=owed),) if situation.has_alternatives else ()
    case = add_offered_case(db, alternatives=alternatives, refund=("3060.00", owed))
    db.execute(
        "UPDATE segment SET leg = %s WHERE booking_id = (SELECT booking_id FROM case_ WHERE id = %s)",
        (situation.leg, case.case_id),
    )
    db.execute("UPDATE case_ SET explanation = %s WHERE id = %s", (explanation, case.case_id))
    db.commit()
    return case


@pytest.mark.parametrize("situation", SITUATIONS)
def test_the_hebrew_page_shows_the_fixed_hebrew_text_and_never_the_stored_one(api, db, situation):
    case = set_up(db, situation)
    text = api.get(f"/offers/{case.token}?lang=he").text
    assert f'<details class="panel" open>\n  <summary>{HEADING}</summary>' in text
    assert rights_text("he", situation) in text
    assert MARKER not in text and "Stored explanation" not in text


@pytest.mark.parametrize("situation", SITUATIONS)
def test_the_english_page_still_shows_the_stored_explanation(api, db, situation):
    case = set_up(db, situation)
    text = api.get(f"/offers/{case.token}").text
    assert MARKER in text and "<summary>Your rights under the law</summary>" in text
    assert HEADING not in text and "מידע" not in text


def test_a_hebrew_page_without_a_stored_explanation_has_no_block_like_english(api, db):
    case = set_up(db, SITUATIONS[0], explanation=None)
    assert "<details" not in api.get(f"/offers/{case.token}?lang=he").text
    assert "<details" not in api.get(f"/offers/{case.token}").text


def test_the_hebrew_delay_page_shows_the_hebrew_delay_text(api, db):
    case = set_up(db, SITUATIONS[0])
    db.execute(
        "UPDATE disruption SET type = %s, new_time = %s WHERE id = (SELECT disruption_id FROM case_ WHERE id = %s)",
        (DELAY_5H, datetime(2026, 12, 8, 19, 30, tzinfo=timezone.utc), case.case_id),
    )
    db.commit()
    text = api.get(f"/offers/{case.token}?lang=he").text
    assert rights_text("he", delayed=True) in text
    assert MARKER not in text
    assert "section 7(a)" in api.get(f"/offers/{case.token}").text  # English: unchanged fixed text


def test_the_headers_of_the_hebrew_rights_page_are_unchanged(api, db):
    from app.pages import PAGE_HEADERS

    case = set_up(db, SITUATIONS[0])
    response = api.get(f"/offers/{case.token}?lang=he")
    for name, value in PAGE_HEADERS.items():
        assert response.headers[name] == value


# ---------- the preview samples ----------


def test_the_preview_writes_every_situation_in_hebrew_without_anything_external(tmp_path):
    spec = importlib.util.spec_from_file_location("preview_ui", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    written = module.render_rights(tmp_path, "he")
    assert len(written) == 9  # eight situations and a delay
    for path in written:
        html = strip_logo(path.read_text(encoding="utf-8"))
        assert HEADING in html and "Stored explanation" not in html and "About your rights" not in html, path.name
        for needle in ("http://", "https://", "<script", "<link", "<img", "@import", "url("):
            assert needle not in html.lower(), (path.name, needle)
