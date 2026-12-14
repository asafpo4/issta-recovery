"""PR 19, slice 1b-1: the Hebrew traveler pages and the ?lang= switch.

The pages are rendered from the templates (no database) and through the server (with the page fixtures).
The stored rights text is English model text; in Hebrew it must never show (slice 1b-2 fills the Hebrew block).
"""

import importlib.util
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.pages import NOT_FOUND, PAGE_HEADERS, HideOfferToken, render
from app.texts import t
from tests.helpers import add_offered_case, strip_logo
from tests.test_pages import alt, api  # noqa: F401  (the page tests' client fixture and alternative builder)

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "preview_ui.py"
TOKEN = "A" * 43
RIGHTS_MARKER = "Marker sentence for the Hebrew test: 7f3a9c, the stored rights text."
SWITCH = re.compile(r'<p class="switch">.*?</p>', re.S)


@pytest.fixture(scope="module")
def preview():
    spec = importlib.util.spec_from_file_location("preview_ui", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def hrefs_and_actions(html: str) -> list[str]:
    return re.findall(r'(?:href|action)="([^"]*)"', SWITCH.sub("", html))


# ---------- the language attributes ----------


def test_hebrew_is_rtl_and_english_is_ltr():
    he = render("message.html", {**NOT_FOUND.context, "lang": "he", "demo_back": False})
    en = render("message.html", {**NOT_FOUND.context, "lang": "en", "demo_back": False})
    assert '<html lang="he" dir="rtl">' in he
    assert '<html lang="en" dir="ltr">' in en


@pytest.mark.parametrize("value", [None, "", "fr", "HE"])
def test_a_missing_or_bad_language_is_english(value):
    context = {**NOT_FOUND.context, "demo_back": False}
    if value is not None:
        context["lang"] = value
    assert '<html lang="en" dir="ltr">' in render("message.html", context)


def test_the_error_page_title_and_text_are_in_hebrew_in_hebrew_mode():
    html = render(NOT_FOUND.template, {**NOT_FOUND.context, "lang": "he", "demo_back": False})
    assert t("error.not_found.title", "he") in html and t("error.not_found.text", "he") in html
    assert "Page not found" not in html


def test_the_error_page_title_is_the_old_english_in_english_mode():
    html = render(NOT_FOUND.template, {**NOT_FOUND.context, "demo_back": False})
    assert "<title>Page not found</title>" in html


def test_the_title_of_a_message_page_still_takes_a_raw_title():
    # demo.py passes a plain title and text: those must still show as given.
    html = render("message.html", {"title": "Refused", "text": "This request came from another site.", "demo_back": False})
    assert "Refused" in html and "This request came from another site." in html


# ---------- the server: the switch and the links ----------


def test_the_offers_page_in_hebrew_has_hebrew_texts_and_ltr_numbers(api, db):
    case = add_offered_case(db, alternatives=(alt("6H900"),), refund=("3060.00", "1530.00"))
    text = api.get(f"/offers/{case.token}?lang=he").text
    assert '<html lang="he" dir="rtl">' in text
    assert "בחירת הטיסה הזו" in text and "Choose this flight" not in text
    assert "<bdi>6H900</bdi>" in text
    assert "<bdi>3,060.00 ₪</bdi>" in text and "NIS" not in text


def test_every_href_and_form_action_on_a_hebrew_page_carries_the_language(api, db):
    case = add_offered_case(db, alternatives=(alt("6H900"),), refund=("3060.00", "1530.00"))
    text = api.get(f"/offers/{case.token}?lang=he").text
    found = hrefs_and_actions(text)
    assert len(found) == 3  # one choice form per alternative and one for the refund
    for value in found:
        assert "lang=he" in value, value


def test_the_switch_link_is_on_the_traveler_pages_in_both_languages(api, db):
    case = add_offered_case(db, alternatives=(alt("6H900"),), refund=("3060.00", "1530.00"))
    english = api.get(f"/offers/{case.token}").text
    hebrew = api.get(f"/offers/{case.token}?lang=he").text
    # A query only: the link never repeats the token, so an error page stays token-free (test_pages).
    assert '<p class="switch"><a href="?lang=he">עברית</a></p>' in english
    assert '<p class="switch"><a href="?lang=en">English</a></p>' in hebrew


def test_a_refused_choice_in_hebrew_has_no_switch_link_and_no_token(api, db):
    # Option A: a refused POST page shows no switch link and never the token (the old rule for error pages).
    # Two refusals: a bad offer id, and an expired token.
    case = add_offered_case(db, alternatives=(alt("6H900"),), refund=("3060.00", "1530.00"))
    bad_id = api.post(f"/offers/{case.token}/choose?lang=he", data={"offer_id": "999999"}, follow_redirects=False)
    expired = add_offered_case(
        db, alternatives=(alt("6H901"),), refund=("3060.00", "1530.00"),
        token_expires_at=datetime(2000, 1, 1, tzinfo=timezone.utc), cancelled_flight_number="6H777",
    )
    old = api.post(f"/offers/{expired.token}/choose?lang=he", data={"offer_id": str(expired.offer_ids[0])},
                   follow_redirects=False)
    for response, status in ((bad_id, 404), (old, 410)):
        assert response.status_code == status
        assert '<html lang="he" dir="rtl">' in response.text
        assert 'class="switch"' not in response.text
        assert case.token not in response.text and expired.token not in response.text


def test_a_choice_on_a_hebrew_page_is_redirected_in_hebrew(api, db):
    case = add_offered_case(db, alternatives=(alt("6H900"),), refund=("3060.00", "1530.00"))
    offer_id = case.offer_ids[0]
    response = api.post(f"/offers/{case.token}/choose?lang=he", data={"offer_id": str(offer_id)}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == f"/offers/{case.token}?lang=he"


def test_a_refused_choice_on_a_hebrew_page_gives_the_hebrew_error(api, db):
    case = add_offered_case(db, alternatives=(alt("6H900"),), refund=("3060.00", "1530.00"))
    response = api.post(f"/offers/{case.token}/choose?lang=he", data={"offer_id": "999999"}, follow_redirects=False)
    assert response.status_code == 404
    assert '<html lang="he" dir="rtl">' in response.text
    assert t("error.not_found.title", "he") in response.text


def test_the_stored_rights_text_never_shows_on_a_hebrew_page():
    context = {
        "token": TOKEN, "alternatives": [], "refund": None, "explanation": RIGHTS_MARKER,
        "delayed": False, "late_by": None, "new_time": None, "lang": "he", "demo_back": False,
    }
    assert RIGHTS_MARKER not in render("offers.html", context)
    context["lang"] = "en"
    assert RIGHTS_MARKER in render("offers.html", context)  # English keeps it


# ---------- the sample pages and the outside world ----------


def test_the_hebrew_samples_have_no_english_money_and_some_shekel(preview, tmp_path):
    preview.render_all(tmp_path, "he")
    text = (tmp_path / "offers-two-alternatives-he.html").read_text(encoding="utf-8")
    assert "₪" in text and "NIS" not in text


@pytest.mark.parametrize("needle", ["http://", "https://", "<script", "<link", "<img", "@import", "url("])
def test_no_hebrew_page_loads_anything_from_outside(preview, tmp_path, needle):
    preview.render_all(tmp_path, "he")
    for path in tmp_path.glob("*-he.html"):
        html = strip_logo(path.read_text(encoding="utf-8"))
        assert needle not in html.lower(), path.name


def test_the_headers_of_a_hebrew_page_are_unchanged(api, db):
    case = add_offered_case(db, alternatives=(alt("6H900"),), refund=("3060.00", "1530.00"))
    response = api.get(f"/offers/{case.token}?lang=he")
    for name, value in PAGE_HEADERS.items():
        assert response.headers[name] == value


def test_the_access_log_filter_hides_the_token_and_keeps_the_language():
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d', None, None
    )
    record.args = ("1.2.3.4:5", "GET", f"/offers/{TOKEN}?lang=he", "1.1", 200)
    HideOfferToken().filter(record)
    assert record.args[2] == "/offers/<hidden>?lang=he"
    assert TOKEN not in str(record.args)
