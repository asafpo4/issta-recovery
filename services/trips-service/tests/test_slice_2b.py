"""PR 19, slice 2b: the calendar file and its link, the time left, the "suggested" chip, the print hint, the spacing."""

import hashlib
import html as htmllib
import importlib.util
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app import texts
from app.pages import PAGE_HEADERS, render
from app.texts import TEXTS, time_left
from tests.helpers import add_offered_case, strip_logo, without_logo
from tests.test_pages import LATER, NOW, UTC, alt, api  # noqa: F401
from tests.test_ical import unfold

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "preview_ui.py"
CSS = (Path(__file__).resolve().parents[1] / "app" / "templates" / "ui.css").read_text(encoding="utf-8")
PAST = NOW - timedelta(hours=1)
WHEN = datetime(2026, 12, 8, 13, 30, tzinfo=UTC)
CHIP = "Suggested by our system"
PRINT_HINT = "To keep a copy, use your browser's Print and choose Save as PDF."


def done_alternative(db, direction="D", number="6H900", **more):
    """A DONE case that chose its alternative (index 0). offer_ids = [alternative, refund]."""
    return add_offered_case(
        db, status="DONE", chosen=0, alternatives=(alt(number, when=WHEN, direction=direction),),
        refund=("3060.00", "1530.00"), **more
    )


def ics(api, token, lang=None):
    return api.get(f"/offers/{token}/calendar.ics" + (f"?lang={lang}" if lang else ""))


# ---------- step 0: the two small fixes ----------


def test_the_hebrew_keep_flight_sentence_says_the_one_thing_once():
    he = TEXTS["keep_flight"].he
    assert he == "אפשר גם להישאר על הטיסה: אין צורך לעשות דבר, והטיסה תתקיים בשעה החדשה. במקרה כזה אין החזר כספי."
    assert he.count("לעשות דבר") == 1 and TEXTS["keep_flight"].review


def test_the_buttons_of_the_confirm_page_have_a_gap_from_the_spacing_scale():
    html = render("confirm.html", {"lang": "en", "token": "A" * 43, "demo_back": False, "offer": {
        "id": 1, "kind": "REFUND", "amount": "1", "compensation": "0", "hotel": ""}})
    assert 'class="actions"' in html and ">Confirm</button>" in html and ">Back</a>" in html
    rule = re.search(r"\.actions form\s*\{([^}]*)\}", CSS)
    assert rule and "margin-block-end: var(--space-" in rule.group(1)


# ---------- the calendar file ----------


def test_the_calendar_of_a_done_alternative_is_the_planned_file(api, db):
    case = done_alternative(db)
    response = ics(api, case.token)
    assert response.status_code == 200
    uid = hashlib.sha256(f"issta-trip-rescue-case-{case.case_id}".encode()).hexdigest()[:32] + "@trips.invalid"
    assert response.text.split("\r\n") == [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Issta Trip Rescue//Trips//EN", "BEGIN:VEVENT",
        f"UID:{uid}", "DTSTAMP:20261205T090000Z", "DTSTART:20261208T133000Z",
        "SUMMARY:Flight 6H900 to ATH (departs)", "END:VEVENT", "END:VCALENDAR", "",
    ]


def test_the_return_flight_summary_says_arrives_in_israel(api, db):
    case = done_alternative(db, direction="A")
    assert "SUMMARY:Flight 6H900 arrives in Israel\r\n" in ics(api, case.token).text


def test_the_file_is_crlf_short_lines_in_utc_and_has_no_personal_data(api, db):
    case = done_alternative(db)
    text = ics(api, case.token).content.decode("utf-8")
    assert "\n" not in text.replace("\r\n", "")
    assert all(len(line.encode()) <= 75 for line in text.split("\r\n"))
    assert "DTEND" not in text and case.token not in text
    # Only the lines of the exact-lines test exist: no name, no email, no booking id. The one '@' is the UID's suffix.
    assert [line for line in unfold(text) if "@" in line] == [line for line in unfold(text) if line.startswith("UID:")]


def test_the_headers_are_the_page_headers_plus_the_calendar_type(api, db):
    case = done_alternative(db)
    response = ics(api, case.token)
    for name, value in PAGE_HEADERS.items():
        assert response.headers[name.lower()] == value
    assert response.headers["content-type"] == "text/calendar; charset=utf-8"
    assert response.headers["content-disposition"] == 'attachment; filename="flight.ics"'


@pytest.mark.parametrize("token", ["abc", "a" * 44, "a" * 42 + "!", "B" * 43])
def test_a_bad_or_unknown_token_gives_the_404_page(api, db, token):
    response = without_logo(ics(api, token))
    assert response.status_code == 404 and token not in response.text
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["content-security-policy"] == PAGE_HEADERS["Content-Security-Policy"]


def test_all_the_refusals_look_like_a_bad_token(api, db):
    refused = ics(api, "B" * 43)
    def both(number):
        return dict(alternatives=(alt(number),), refund=("3060.00", "1530.00"))
    refund = add_offered_case(db, status="DONE", chosen=1, cancelled_flight_number="6H201", **both("6H301"))
    chosen = add_offered_case(db, status="CHOSEN", chosen=0, cancelled_flight_number="6H202", **both("6H302"))
    offered = add_offered_case(db, cancelled_flight_number="6H203", **both("6H303"))
    expired = done_alternative(db, token_expires_at=PAST, cancelled_flight_number="6H204", number="6H304")
    for case in (refund, chosen, offered, expired):
        response = ics(api, case.token)
        assert response.status_code == 404
        assert response.text == refused.text and case.token not in response.text


def test_the_404_follows_the_language_of_the_link(api, db):
    refund = add_offered_case(db, status="DONE", chosen=1, alternatives=(alt("6H900"),), refund=("3060.00", "1530.00"))
    assert ics(api, refund.token, "he").text == ics(api, "B" * 43, "he").text
    assert 'lang="he"' in ics(api, "B" * 43, "he").text


def test_the_calendar_reads_only(api, db):
    case = done_alternative(db)
    before = db.execute("SELECT id, status, chosen_offer_id FROM case_ ORDER BY id").fetchall()
    ics(api, case.token)
    assert db.execute("SELECT id, status, chosen_offer_id FROM case_ ORDER BY id").fetchall() == before


# ---------- the link on the chosen page ----------


@pytest.mark.parametrize("lang, label", [(None, "Add to calendar"), ("he", TEXTS["chosen.calendar"].he)])
def test_the_chosen_page_links_to_the_calendar_for_an_alternative(api, db, lang, label):
    case = done_alternative(db)
    html = api.get(f"/offers/{case.token}" + (f"?lang={lang}" if lang else "")).text
    suffix = f"?lang={lang}" if lang else ""
    assert f'href="/offers/{case.token}/calendar.ics{suffix}"' in html and label in html


def test_the_chosen_page_of_a_refund_has_no_calendar_link(api, db):
    case = add_offered_case(db, status="DONE", chosen=1, alternatives=(alt("6H900"),), refund=("3060.00", "1530.00"))
    assert "calendar.ics" not in api.get(f"/offers/{case.token}").text


def test_an_unfinished_choice_has_no_calendar_link(api, db):
    case = add_offered_case(db, status="CHOSEN", chosen=0, alternatives=(alt("6H900"),), refund=("3060.00", "1530.00"))
    assert "calendar.ics" not in api.get(f"/offers/{case.token}").text


# ---------- time left ----------


@pytest.mark.parametrize("delta, en, he", [
    (timedelta(minutes=42), "about 42 minutes left", "נותרו כ-<bdi>42</bdi> דקות"),
    (timedelta(minutes=1, seconds=30), "about 1 minute left", "נותרה כדקה אחת"),
    (timedelta(minutes=119), "about 119 minutes left", "נותרו כ-<bdi>119</bdi> דקות"),
    (timedelta(hours=2), "about 2 hours left", "נותרו כ-<bdi>2</bdi> שעות"),
    (timedelta(hours=3, minutes=40), "about 3 hours left", "נותרו כ-<bdi>3</bdi> שעות"),
    (timedelta(seconds=59), "less than a minute left", "נותר פחות מדקה"),
])
def test_time_left_text(delta, en, he):
    assert time_left(delta, "en") == en and time_left(delta, "he") == he


def alternatives_case(db, expires_first, expires_second=LATER, numbers=("6H900", "6H901"), **more):
    return add_offered_case(
        db, **more, alternatives=(alt(numbers[0], expires=expires_first), alt(numbers[1], when=WHEN + timedelta(days=1), expires=expires_second)),
        refund=("3060.00", "1530.00"),
    )


@pytest.mark.parametrize("delta, en", [
    (timedelta(minutes=42), "about 42 minutes left"),
    (timedelta(hours=3), "about 3 hours left"),
    (timedelta(seconds=30), "less than a minute left"),
])
def test_the_offers_page_shows_the_time_left_and_keeps_the_held_until_text(api, db, delta, en):
    case = alternatives_case(db, NOW + delta)
    html = api.get(f"/offers/{case.token}").text
    assert en in html
    held = re.findall(r'<span class="chip chip-ok">(Held until [^<]*)</span>', html)
    assert len(held) == 2 and held[0].startswith("Held until ") and held[0].endswith("(Israel time)")


def test_the_offers_page_in_hebrew_shows_the_time_left(api, db):
    case = alternatives_case(db, NOW + timedelta(minutes=42))
    assert "נותרו כ-<bdi>42</bdi> דקות" in api.get(f"/offers/{case.token}?lang=he").text


def test_an_ended_hold_has_no_time_left(api, db):
    case = alternatives_case(db, PAST, PAST)
    html = api.get(f"/offers/{case.token}").text
    assert "left" not in html.split("</header>")[1].split("Refund")[0]


def test_the_confirm_page_shows_the_held_line_with_the_time_left(api, db):
    case = alternatives_case(db, NOW + timedelta(minutes=42))
    html = api.get(f"/offers/{case.token}/confirm?offer={case.offer_ids[0]}").text
    assert "Held until " in html and "about 42 minutes left" in html
    he = api.get(f"/offers/{case.token}/confirm?offer={case.offer_ids[0]}&lang=he").text
    assert "נותרו כ-<bdi>42</bdi> דקות" in he
    refund = api.get(f"/offers/{case.token}/confirm?offer={case.offer_ids[2]}").text
    assert "left" not in refund.split("</header>")[1]


# ---------- the "suggested" chip ----------


def card_of(html, number):
    return html.split(f"<h2>Option {number}</h2>")[1].split("</section>")[0]


def test_the_chip_is_on_the_first_of_two_held_alternatives_only(api, db):
    case = alternatives_case(db, LATER)
    html = api.get(f"/offers/{case.token}").text
    assert html.count(CHIP) == 1 and CHIP in card_of(html, 1) and CHIP not in card_of(html, 2)
    assert CHIP not in html.split("<h2>Refund</h2>")[1]


def test_no_chip_when_only_one_alternative_is_still_held(api, db):
    # The first hold ended, so ONE alternative is held: no chip.
    case = alternatives_case(db, PAST)
    assert CHIP not in api.get(f"/offers/{case.token}").text


def test_no_chip_with_one_alternative(api, db):
    case = add_offered_case(db, alternatives=(alt("6H900"),), refund=("3060.00", "1530.00"))
    assert CHIP not in api.get(f"/offers/{case.token}").text


def test_no_chip_with_a_refund_only_case(api, db):
    case = add_offered_case(db, status="CONTACT", refund=("3060.00", "1530.00"))
    assert CHIP not in api.get(f"/offers/{case.token}").text


def test_the_chip_in_hebrew_and_it_needs_review():
    assert TEXTS["offers.recommended"].en == CHIP and TEXTS["offers.recommended"].review is True
    assert TEXTS["offers.recommended"].he


def test_the_chip_in_hebrew_shows_on_the_hebrew_page(api, db):
    case = alternatives_case(db, LATER)
    html = api.get(f"/offers/{case.token}?lang=he").text
    assert html.count(TEXTS["offers.recommended"].he) == 1


# ---------- print ----------


def test_the_confirmed_page_has_the_print_sentence_in_both_languages(api, db):
    case = done_alternative(db)
    assert PRINT_HINT in htmllib.unescape(api.get(f"/offers/{case.token}").text)
    assert TEXTS["chosen.print"].he in api.get(f"/offers/{case.token}?lang=he").text


def test_the_print_sentence_is_only_on_a_finished_choice(api, db):
    case = add_offered_case(db, status="CHOSEN", chosen=0, alternatives=(alt("6H900"),), refund=("3060.00", "1530.00"))
    assert PRINT_HINT not in api.get(f"/offers/{case.token}").text


def test_the_print_stylesheet_hides_the_switch_the_buttons_the_strip_and_the_hint():
    block = re.search(r"@media print \{(.*?)\n\}", CSS, re.S).group(1)
    hidden = re.search(r"([^{}]*)\{\s*display: none;\s*\}", block).group(1)
    for selector in ("button", ".btn", ".back", ".steps", ".switch", ".print-hint"):
        assert selector in hidden


# ---------- no external resource, valid pages ----------


@pytest.mark.parametrize("lang", [None, "he"])
def test_the_new_pages_load_nothing_from_outside_and_are_balanced(api, db, lang):
    case = done_alternative(db)
    two = alternatives_case(db, NOW + timedelta(minutes=42), cancelled_flight_number="6H205", numbers=("6H910", "6H911"))
    suffix = f"?lang={lang}" if lang else ""
    pages = [api.get(f"/offers/{case.token}{suffix}").text, api.get(f"/offers/{two.token}{suffix}").text,
             api.get(f"/offers/{two.token}/confirm?offer={two.offer_ids[0]}" + (f"&lang={lang}" if lang else "")).text]
    for html in pages:
        html = strip_logo(html)
        for needle in ("http://", "https://", "<script", "<link", "<img", "@import", "url("):
            assert needle not in html
        assert html.startswith("<!doctype html>") and html.rstrip().endswith("</html>")
        for tag in ("div", "section", "span", "p", "form", "header", "details", "ol", "li", "a"):
            assert len(re.findall(rf"<{tag}[ >]", html)) == html.count(f"</{tag}>")
        assert f'lang="{lang or "en"}"' in html


# ---------- the preview samples ----------


@pytest.fixture
def preview():
    spec = importlib.util.spec_from_file_location("preview_ui", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_preview_has_the_calendar_and_the_time_left_and_chip_samples(preview, tmp_path):
    preview.render_hints(tmp_path, "en")
    chosen = (tmp_path / "hint-chosen-calendar-en.html").read_text(encoding="utf-8")
    offers = (tmp_path / "hint-offers-time-left-en.html").read_text(encoding="utf-8")
    assert "Add to calendar" in chosen and "calendar.ics" in chosen and PRINT_HINT in htmllib.unescape(chosen)
    assert CHIP in offers and "about 42 minutes left" in offers
    preview.render_hints(tmp_path, "he")
    assert TEXTS["offers.recommended"].he in (tmp_path / "hint-offers-time-left-he.html").read_text(encoding="utf-8")
