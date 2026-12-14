"""PR 19, slice 1a: the new look of the traveler pages (English only).

The sample pages of scripts/preview_ui.py are rendered with no database. The last tests use the real page.
"""

import importlib.util
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.pages import PAGE_HEADERS, TEMPLATES_DIR, render
from tests.test_pages import alt, api  # noqa: F401  (the page tests' client fixture and alternative builder)
from tests.helpers import add_offered_case

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "preview_ui.py"
UTC = timezone.utc
LATER = datetime(2099, 1, 1, tzinfo=UTC)


@pytest.fixture(scope="module")
def pages(tmp_path_factory):
    spec = importlib.util.spec_from_file_location("preview_ui", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    out = tmp_path_factory.mktemp("ui")
    module.render_all(out, "en")
    return {path.name.removesuffix("-en.html"): path.read_text(encoding="utf-8") for path in out.glob("*-en.html")}


def test_every_sample_page_is_there(pages):
    assert len(pages) == 14 and "offers-return-arrival" in pages  # the 12 files of slice 0 and the 2 confirm pages


# ---------- no external resource ----------


@pytest.mark.parametrize("needle", ["http://", "https://", "<script", "<link", "<img", "@import", "url("])
def test_no_page_loads_anything_from_outside(pages, needle):
    for name, html in pages.items():
        if needle == "<img":
            # The logo is the only image, and it is inline: every <img> must have a src that is a PNG data: URI.
            for tag in re.findall(r"<img\b[^>]*>", html, flags=re.IGNORECASE):
                src = re.search(r'\ssrc="([^"]*)"', tag)
                assert src and src.group(1).startswith("data:image/png;base64,"), f"{name} has an image that is not inline"
            continue
        assert needle not in html.lower(), f"{name} contains {needle}"


def test_the_css_is_inline_in_the_page_and_the_file_has_no_external_url():
    css = (TEMPLATES_DIR / "ui.css").read_text(encoding="utf-8")
    assert "http" not in css and "@import" not in css and "url(" not in css
    html = render("message.html", {"title": "T", "text": "x", "demo_back": False})
    assert css.strip()[:60] in html  # the file is in the page, so no second request and no CSP change


def test_the_css_uses_logical_properties_only():
    css = (TEMPLATES_DIR / "ui.css").read_text(encoding="utf-8")
    for physical in ("margin-left", "margin-right", "padding-left", "padding-right", "border-left", "border-right",
                     "text-align: left", "text-align: right", "float:", "left:", "right:"):
        assert physical not in css, physical


def test_the_css_has_dark_mode_and_a_focus_ring_and_big_buttons():
    css = (TEMPLATES_DIR / "ui.css").read_text(encoding="utf-8")
    assert "prefers-color-scheme: dark" in css
    assert ":focus-visible" in css
    assert "min-height: 44px" in css


def test_the_css_never_contains_words_the_page_tests_look_for():
    # Older tests assert that these words are NOT on a page that has no such text. The shared CSS is on every page.
    css = (TEMPLATES_DIR / "ui.css").read_text(encoding="utf-8").lower()
    for word in ("rights", "cancel", "pre-line", "0.00", "flight ", "bad"):
        assert word not in css, word


# ---------- the headers do not change ----------


def test_the_page_headers_are_the_same_as_before_this_pr():
    assert PAGE_HEADERS == {
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "X-Robots-Tag": "noindex",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; form-action 'self'; frame-ancestors 'none'",
    }


# ---------- the structure of every page ----------


def test_every_page_has_lang_title_one_h1_and_real_buttons(pages):
    for name, html in pages.items():
        assert '<html lang="en"' in html, name
        assert re.search(r"<title>[^<]+</title>", html), name
        assert html.count("<h1") == 1, name
        assert "<meta name=\"viewport\"" in html, name
        assert 'type="submit"' not in html or "<button" in html, name
        assert "<input type=\"button\"" not in html and "role=\"button\"" not in html, name


def test_every_choice_is_a_button_element_inside_a_form(pages):
    html = pages["offers-two-alternatives"]
    assert html.count("<form") == 3 and html.count("<button") == 3
    assert "Choose this flight</button>" in html and "Choose the refund</button>" in html


# ---------- the progress strip ----------


def strip(html):
    """(label, state) of every step. State is 'current' (aria-current), 'done' or 'todo'."""
    found = re.findall(r'<li class="step( is-done| is-current)?"( aria-current="step")?>\s*<span class="step-dot"[^>]*>.*?</span>\s*<span class="step-name">([^<]+)</span>', html, re.S)
    return [(label.strip(), "current" if current else ("done" if cls.strip() == "is-done" else "todo")) for cls, current, label in found]


def test_the_offers_page_is_at_step_1(pages):
    for name in ("offers-two-alternatives", "offers-delay", "offers-hold-ended", "offers-own-flight"):
        assert strip(pages[name]) == [("Offer", "current"), ("Review", "todo"), ("Confirmed", "todo")], name


def test_the_confirmed_page_is_at_step_3(pages):
    for name in ("chosen-alternative", "chosen-refund"):
        assert strip(pages[name]) == [("Offer", "done"), ("Review", "done"), ("Confirmed", "current")], name


def test_an_error_page_has_no_progress_strip(pages):
    for name, html in pages.items():
        if name.startswith("error-"):
            assert 'class="steps"' not in html, name


def test_exactly_one_step_is_current(pages):
    for name, html in pages.items():
        assert html.count('aria-current="step"') == (0 if name.startswith("error-") else 1), name


# ---------- the label of the time ----------


def test_direction_d_says_departs_and_direction_a_says_arrives_in_israel(pages):
    assert "Departs " in pages["offers-two-alternatives"] and "Arrives in Israel" not in pages["offers-two-alternatives"]
    html = pages["offers-return-arrival"]
    assert "Arrives in Israel" in html and "Departs" not in html


def test_the_chosen_template_uses_the_same_labels(pages):
    assert "Departs " in pages["chosen-alternative"]
    chosen = {"id": 1, "kind": "ALTERNATIVE", "flight_number": "6H802", "direction": "A", "route": "ATH to Ben Gurion",
              "departs": "2026-12-08 15:30", "compensation": "none owed", "hotel": ""}
    html = render("chosen.html", {"done": True, "chosen": chosen, "token": "A" * 43, "delayed": False,
                                  "hotel_contact": None, "demo_back": False})
    assert "Arrives in Israel 2026-12-08 15:30" in html and "Departs" not in html


def test_the_real_offers_page_labels_an_arriving_flight(api, db):
    arriving = alt("6H802", direction="A", airport_code="ATH")
    case = add_offered_case(db, alternatives=(arriving, alt("6H900")), refund=("3060.00", "1530.00"))
    text = api.get(f"/offers/{case.token}").text
    assert "Arrives in Israel 2026-12-08 15:30" in text and text.count("Departs 2026-12-08 15:30") == 1


def test_the_real_chosen_page_labels_an_arriving_flight(api, db):
    arriving = alt("6H802", direction="A", airport_code="ATH")
    case = add_offered_case(db, status="DONE", alternatives=(arriving,), chosen=0)
    text = api.get(f"/offers/{case.token}").text
    assert "Arrives in Israel 2026-12-08 15:30" in text and "Departs" not in text


# ---------- the parts the user asked for ----------


def test_the_hold_is_a_chip_and_the_exact_old_sentence_is_kept(pages):
    html = pages["offers-two-alternatives"]
    assert re.search(r'<span class="chip[^"]*">Held until [0-9-]+ [0-9:]+ \(Israel time\)</span>', html)
    ended = pages["offers-hold-ended"]
    assert ended.count("This hold ended: no longer held.") == 2  # two ended alternatives in the sample


def test_there_is_a_card_per_alternative_and_one_for_the_refund(pages):
    html = pages["offers-two-alternatives"]
    assert html.count('<section class="card">') == 3
    assert "Suggested by our system" not in html  # the chip comes in slice 2, if its test passes


def test_the_rights_are_in_an_open_details_block_after_the_cards(pages):
    html = pages["offers-two-alternatives"]
    assert re.search(r"<details class=\"[^\"]*\" open>", html)
    assert html.index("Choose the refund") < html.index("<details")
    assert "<summary>" in html and "About your rights\nYour flight was cancelled" in html


def test_a_page_without_an_explanation_has_no_details_block(api, db):
    case = add_offered_case(db, alternatives=(alt(),), refund=("3060.00", "1530.00"))
    assert "<details" not in api.get(f"/offers/{case.token}").text
