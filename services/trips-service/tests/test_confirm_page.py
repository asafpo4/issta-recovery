"""PR 19, slice 2a: GET /offers/{token}/confirm?offer=ID, the read-only page before the choice.

It runs the same checks as POST /offers/{token}/choose and must give the same status and the same page for
every refusal, and it must never write.
"""

import importlib.util
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.pages import PAGE_HEADERS, render
from app.texts import TEXTS, t
from tests.helpers import add_offered_case, strip_logo, without_logo
from tests.test_pages import CSP, HEADERS, NOW, TABLES, alt, api, check_page_headers  # noqa: F401

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "preview_ui.py"
UTC = timezone.utc
PAST = NOW - timedelta(hours=1)
NEW_KEYS = ["confirm.title", "confirm.lead", "confirm.alternative", "confirm.refund", "confirm.button", "confirm.back"]
SWITCH = re.compile(r'<p class="switch">.*?</p>', re.S)


def standard(db, **more):
    """One alternative (6H900, compensation 1530) and the refund. offer_ids = [alternative, refund]."""
    return add_offered_case(db, alternatives=(alt("6H900"),), refund=("3060.00", "1530.00"), **more)


def counts(db) -> dict:
    return {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in TABLES}


def snapshot(db) -> list:
    return db.execute("SELECT id, status, chosen_offer_id, chosen_at FROM case_ ORDER BY id").fetchall()


def confirm(api, token, offer, lang=None):
    url = f"/offers/{token}/confirm?offer={offer}" + (f"&lang={lang}" if lang else "")
    # Without the logo tag, like choose() below: the two pages are compared, and both have the same logo.
    return without_logo(api.get(url, follow_redirects=False))


def choose(api, token, offer, lang=None):
    url = f"/offers/{token}/choose" + (f"?lang={lang}" if lang else "")
    # Without the logo tag: the page is compared with the confirm page, and both have the same logo.
    return without_logo(api.post(url, data={"offer_id": str(offer)}, follow_redirects=False))


def same_refusal(api, db, token, offer, lang=None):
    """The confirm page and the POST give the same status and the same page; nothing is written by the confirm page."""
    before_counts, before_rows = counts(db), snapshot(db)
    got = confirm(api, token, offer, lang)
    assert counts(db) == before_counts and snapshot(db) == before_rows  # the read wrote nothing
    expected = choose(api, token, offer, lang)  # the POST of a refused choice writes nothing either
    assert got.status_code == expected.status_code and got.status_code in (404, 409, 410)
    assert got.text == expected.text
    assert token not in got.text
    check_page_headers(got)
    return got


# ---------- the good page ----------


def test_an_alternative_gets_a_summary_card_and_a_post_form_to_the_existing_endpoint(api, db):
    case = standard(db)
    before = counts(db)
    response = confirm(api, case.token, case.offer_ids[0])
    assert response.status_code == 200
    check_page_headers(response)
    html = response.text
    assert "Flight 6H900, Ben Gurion to ATH" in html
    assert "Departs" in html and "(Israel time)" in html
    assert "Compensation: 1,530.00 NIS" in html
    assert 'method="post"' in html and f'action="/offers/{case.token}/choose"' in html
    assert f'name="offer_id" value="{case.offer_ids[0]}"' in html
    assert ">Confirm</button>" in html and f'href="/offers/{case.token}"' in html and ">Back</a>" in html
    assert counts(db) == before


def test_the_page_is_at_step_2(api, db):
    case = standard(db)
    html = confirm(api, case.token, case.offer_ids[0]).text
    found = re.findall(r'<li class="step( is-done| is-current)?"[^>]*>.*?<span class="step-name">([^<]+)</span>', html, re.S)
    assert [(name, cls.strip()) for cls, name in found] == [("Offer", "is-done"), ("Review", "is-current"), ("Confirmed", "")]


def test_a_return_alternative_says_arrives_in_israel(api, db):
    case = add_offered_case(db, alternatives=(alt("6H902", direction="A"),), refund=("3060.00", "0.00"))
    html = confirm(api, case.token, case.offer_ids[0]).text
    assert "Arrives in Israel" in html and "Departs" not in html


def test_the_refund_shows_the_refund_and_the_compensation_with_it(api, db):
    case = standard(db)
    html = confirm(api, case.token, case.offer_ids[1]).text
    assert "Refund: 3,060.00 NIS" in html and "Compensation with the refund: 1,530.00 NIS" in html
    assert f'name="offer_id" value="{case.offer_ids[1]}"' in html and "Flight 6H900" not in html


def test_the_hotel_line_is_shown(api, db):
    case = standard(db)
    db.execute("UPDATE offer SET hotel = %s WHERE id = %s", ('{"returned": "0", "cancelled": false, "nights_lost": 0, "extra_nights": 1, "late_arrival": false}', case.offer_ids[0]))
    db.commit()
    assert "Hotel: 1 extra night is added, at no cost to you." in confirm(api, case.token, case.offer_ids[0]).text


def test_a_contact_case_can_confirm_the_refund(api, db):
    case = standard(db, status="CONTACT")
    assert confirm(api, case.token, case.offer_ids[1]).status_code == 200


# ---------- the same refusals as the POST ----------


@pytest.mark.parametrize("token", ["abc", "a" * 44, "a" * 42 + "!", "a" * 42 + "é"])
def test_a_bad_token_shape_is_refused_like_the_post(api, db, token):
    got = without_logo(confirm(api, token, 1))
    assert got.status_code == 404 and token not in got.text
    assert got.text == choose(api, token, 1).text


def test_an_unknown_token_is_refused_like_the_post(api, db):
    same_refusal(api, db, "B" * 43, 1)


def test_an_expired_token_is_refused_like_the_post(api, db):
    case = standard(db, token_expires_at=PAST)
    assert same_refusal(api, db, case.token, case.offer_ids[0]).status_code == 410


def test_an_inactive_booking_is_refused_like_the_post(api, db):
    case = standard(db, booking_status="CANCELLED")
    assert same_refusal(api, db, case.token, case.offer_ids[1]).status_code == 410


def test_an_offer_of_another_case_is_refused_like_the_post(api, db):
    mine = standard(db)
    other = add_offered_case(db, alternatives=(alt("6H910"),), refund=("100.00", "0.00"), cancelled_flight_number="6H777")
    assert same_refusal(api, db, mine.token, other.offer_ids[0]).status_code == 404


@pytest.mark.parametrize("offer", ["999999", "0", "-1", "abc", "", "1 2", "1.5"])
def test_a_missing_or_bad_offer_id_is_refused_like_the_post(api, db, offer):
    case = standard(db)
    assert same_refusal(api, db, case.token, offer).status_code == 404


def test_no_offer_parameter_is_a_404(api, db):
    case = standard(db)
    assert api.get(f"/offers/{case.token}/confirm").status_code == 404


def test_a_repeated_offer_parameter_is_a_404(api, db):
    case = standard(db)
    first, second = case.offer_ids
    assert api.get(f"/offers/{case.token}/confirm?offer={first}&offer={second}").status_code == 404


def test_a_hold_that_ended_is_refused_like_the_post_but_the_refund_is_allowed(api, db):
    case = add_offered_case(db, alternatives=(alt("6H900", expires=PAST),), refund=("3060.00", "1530.00"))
    assert same_refusal(api, db, case.token, case.offer_ids[0]).status_code == 409
    assert confirm(api, case.token, case.offer_ids[1]).status_code == 200


def test_a_contact_case_refuses_an_alternative_like_the_post(api, db):
    case = standard(db, status="CONTACT")
    assert same_refusal(api, db, case.token, case.offer_ids[0]).status_code == 409


@pytest.mark.parametrize("status", ["OPEN", "INFORMED"])
def test_a_case_without_a_page_is_refused_like_the_post(api, db, status):
    case = standard(db, status=status)
    assert same_refusal(api, db, case.token, case.offer_ids[1]).status_code == 404


def test_a_chosen_other_offer_is_refused_like_the_post(api, db):
    case = standard(db, status="CHOSEN", chosen=1)
    assert same_refusal(api, db, case.token, case.offer_ids[0]).status_code == 409


def test_the_refusals_in_hebrew_are_the_same_as_the_post_in_hebrew(api, db):
    case = standard(db, token_expires_at=PAST)
    got = same_refusal(api, db, case.token, case.offer_ids[0], lang="he")
    assert 'lang="he" dir="rtl"' in got.text


# ---------- a finished case ----------


@pytest.mark.parametrize("status", ["DONE", "CHOSEN"])
def test_a_finished_choice_redirects_to_the_offers_page(api, db, status):
    case = standard(db, status=status, chosen=0)
    before = counts(db)
    got = confirm(api, case.token, case.offer_ids[0])
    assert got.status_code == 303 and got.headers["location"] == f"/offers/{case.token}"
    assert counts(db) == before


def test_the_redirect_keeps_the_language(api, db):
    case = standard(db, status="DONE", chosen=0)
    got = confirm(api, case.token, case.offer_ids[0], lang="he")
    assert got.status_code == 303 and got.headers["location"] == f"/offers/{case.token}?lang=he"


# ---------- Hebrew ----------


def test_the_hebrew_page_is_rtl_and_every_link_and_form_carries_the_language(api, db):
    case = standard(db)
    html = confirm(api, case.token, case.offer_ids[0], lang="he").text
    assert '<html lang="he" dir="rtl">' in html
    assert t("confirm.button", "he") in html and t("confirm.back", "he") in html
    assert ">Confirm</button>" not in html and "<bdi>6H900</bdi>" in html
    found = re.findall(r'(?:href|action)="([^"]*)"', SWITCH.sub("", html))
    found = [value for value in found if not value.startswith("/demo")]  # the local demo link is not part of the flow
    assert len(found) == 2  # the form action and the back link
    for value in found:
        assert "lang=he" in value, value
    # The POST must come back in Hebrew too: its action keeps ?lang=he.
    assert f'action="/offers/{case.token}/choose?lang=he"' in html


def test_the_switch_link_is_a_query_only_link(api, db):
    case = standard(db)
    assert '<p class="switch"><a href="?lang=he">' in confirm(api, case.token, case.offer_ids[0]).text


def test_the_post_of_the_confirm_form_still_works(api, db):
    case = standard(db)
    html = confirm(api, case.token, case.offer_ids[1]).text
    assert "Review" in html
    response = choose(api, case.token, case.offer_ids[1])
    assert response.status_code == 303  # the existing endpoint, unchanged


# ---------- the offers page leads to the confirm page ----------


def test_the_offers_page_has_get_forms_to_the_confirm_page(api, db):
    case = standard(db)
    html = api.get(f"/offers/{case.token}").text
    assert html.count("<form") == 3 - 1 and html.count("<button") == 2
    assert html.count('method="get"') == 2 and 'method="post"' not in html
    assert html.count(f'action="/offers/{case.token}/confirm"') == 2
    assert f'<input type="hidden" name="offer" value="{case.offer_ids[0]}">' in html
    assert f'<input type="hidden" name="offer" value="{case.offer_ids[1]}">' in html
    assert "Choose this flight</button>" in html and "Choose the refund</button>" in html


def test_the_hebrew_offers_page_forms_send_the_language(api, db):
    case = standard(db)
    html = api.get(f"/offers/{case.token}?lang=he").text
    assert html.count('<input type="hidden" name="lang" value="he">') == 2
    assert "בחירת הטיסה הזו" in html


def test_the_english_offers_forms_send_no_language(api, db):
    case = standard(db)
    assert 'name="lang"' not in api.get(f"/offers/{case.token}").text


# ---------- the texts and the page rules ----------


def test_the_new_texts_exist_in_both_languages():
    for key in NEW_KEYS:
        assert TEXTS[key].en.strip() and TEXTS[key].he.strip(), key
    assert t("confirm.button", "en") == "Confirm" and t("confirm.back", "en") == "Back"


def test_the_page_has_no_external_resource_or_script(api, db):
    case = standard(db)
    for lang in (None, "he"):
        html = strip_logo(confirm(api, case.token, case.offer_ids[0], lang).text)
        assert not re.search(r"<script|<link|<img|<iframe|https?://|src=", html, re.I)


def test_the_headers_are_the_page_headers(api, db):
    case = standard(db)
    response = confirm(api, case.token, case.offer_ids[0])
    for name, value in PAGE_HEADERS.items():
        assert response.headers[name.lower()] == value
    assert response.headers["content-security-policy"] == CSP


def test_the_confirm_page_never_writes_even_for_a_good_choice(api, db):
    case = standard(db)
    before, rows = counts(db), snapshot(db)
    for offer in case.offer_ids:
        assert confirm(api, case.token, offer).status_code == 200
        assert confirm(api, case.token, offer, "he").status_code == 200
    assert counts(db) == before and snapshot(db) == rows


def test_the_token_is_hidden_in_the_access_log_path():
    from app.pages import TOKEN_IN_PATH

    assert TOKEN_IN_PATH.sub("/offers/<hidden>", "/offers/" + "A" * 43 + "/confirm?offer=1") == "/offers/<hidden>/confirm?offer=1"


# ---------- the preview samples ----------


def test_the_preview_writes_the_confirm_pages(tmp_path):
    spec = importlib.util.spec_from_file_location("preview_ui", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for lang in ("en", "he"):
        module.render_all(tmp_path, lang)
        for name in ("confirm-alternative", "confirm-refund"):
            html = (tmp_path / f"{name}-{lang}.html").read_text(encoding="utf-8")
            assert f'lang="{lang}"' in html and t("confirm.button", lang) in html
