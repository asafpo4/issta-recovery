"""PR 19, slice 3: the demo page in Hebrew (?lang=he) on the shared design. English stays exactly as it was.

The demo is for the presenter. Its tables, buttons, forms and redirects keep the language in the query, and the
stored notification texts (English emails) are shown unchanged, left to right.
"""

import html as htmllib
import importlib.util
import re
from datetime import timedelta
from pathlib import Path

import pytest

from app import texts
from app.demo import LEG_LABELS, TIME_CHANGES, TIMER_SHIFTS
from app.messages import route_text
from app.pages import PAGE_HEADERS
from tests.helpers import FakeAgent, add_flight_with_booking, add_offered_case, strip_logo
from tests.test_demo import FORM, NOW, api, suppliers  # noqa: F401  (the page tests' fixtures)
from tests.test_demo_key import KEY, basic, set_aws

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "preview_ui.py"
HEBREW = re.compile(r"[֐-׿]")
NEEDLES = ("http://", "https://", "<script", "<link", "<img", "@import", "url(")
NOTE_BODY = "Your flight was cancelled. Choose here: LINK & more"


def without_switch(html: str) -> str:
    """The page without its language switch: the switch shows the OTHER language's name on purpose."""
    return re.sub(r'<p class="switch">.*?</p>', "", html, flags=re.S)


@pytest.fixture
def flight(db):
    add_flight_with_booking(db, scheduled_time=NOW + timedelta(days=3))
    db.commit()
    return db.execute("SELECT id FROM flight ORDER BY id LIMIT 1").fetchone()[0]


def with_notification(db):
    case = add_offered_case(db, alternatives=(), refund=("3060.00", "0.00"))
    db.execute("INSERT INTO notification (case_id, channel, body) VALUES (%s, 'email', %s)", (case.case_id, NOTE_BODY))
    db.commit()
    return case


# ---------- English stays English, Hebrew is Hebrew ----------


def test_the_english_page_has_no_hebrew_letters_and_is_left_to_right(api, flight):
    html = api.get("/demo").text
    assert '<html lang="en" dir="ltr">' in html
    assert not HEBREW.search(without_switch(html))


def test_the_hebrew_page_is_right_to_left_and_in_hebrew(api, flight):
    response = api.get("/demo?lang=he")
    assert response.status_code == 200
    html = response.text
    assert '<html lang="he" dir="rtl">' in html
    assert texts.t("demo.title", "he") in html and texts.t("demo.cancel", "he") in html
    assert texts.t("demo.outbound_heading", "he") in html


def test_the_hebrew_page_has_the_same_headers(api, flight):
    response = api.get("/demo?lang=he")
    for name, value in PAGE_HEADERS.items():
        assert response.headers[name] == value


def test_the_hebrew_page_loads_nothing_from_outside(api, flight):
    html = strip_logo(api.get("/demo?lang=he").text)
    for needle in NEEDLES:
        assert needle not in html


def test_the_hebrew_page_has_a_switch_link_to_english(api, flight):
    html = api.get("/demo?lang=he").text
    assert f'<p class="switch"><a href="?lang=en">{texts.t("switch", "he")}</a></p>' in html


def test_the_english_page_has_a_switch_link_to_hebrew(api, flight):
    html = api.get("/demo").text
    assert f'<p class="switch"><a href="?lang=he">{texts.t("switch", "en")}</a></p>' in html


# ---------- every link and form action keeps the language ----------


def test_every_link_and_form_action_in_hebrew_keeps_lang_he_except_the_switch(api, db, flight, suppliers):
    with_notification(db)
    html = api.get("/demo?lang=he").text
    targets = re.findall(r'(?:href|action|formaction)="([^"]*)"', html)
    switch = [target for target in targets if target == "?lang=en"]
    others = [target for target in targets if target != "?lang=en"]
    assert len(switch) == 1
    assert others and all("lang=he" in target for target in others)


def test_the_english_actions_have_no_lang_in_them(api, flight):
    html = api.get("/demo").text
    assert 'action="/demo/cancel"' in html and 'formaction="/demo/delay"' in html and 'action="/demo/timers"' in html


# ---------- the redirect after a button keeps the language ----------


def test_the_cancel_in_hebrew_redirects_to_the_hebrew_page(api, db, flight, suppliers):
    response = api.post("/demo/cancel?lang=he", data={"flight_id": str(flight)}, headers=FORM, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/demo?lang=he"


def test_the_delay_in_hebrew_redirects_to_the_hebrew_page(api, db, flight, suppliers):
    body = {"flight_id": str(flight), "minutes": "180"}
    response = api.post("/demo/delay?lang=he", data=body, headers=FORM, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/demo?lang=he"


def test_the_timers_in_hebrew_redirect_to_the_hebrew_page(api, db, flight, suppliers, monkeypatch):
    from app.agent import get_agent_client
    from app.main import app

    app.dependency_overrides[get_agent_client] = lambda: FakeAgent().client
    response = api.post("/demo/timers?lang=he", data={"shift": "0"}, headers=FORM, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/demo?lang=he"


def test_a_refused_button_in_hebrew_is_a_hebrew_message_page(api, db, flight, suppliers):
    response = api.post("/demo/cancel?lang=he", data={"flight_id": "999999"}, headers=FORM, follow_redirects=False)
    assert response.status_code == 404
    assert texts.t("demo.not_here.title", "he") in response.text and '<html lang="he" dir="rtl">' in response.text


# ---------- the stored notifications: unchanged, left to right ----------


@pytest.mark.parametrize("path", ["/demo", "/demo?lang=he"])
def test_the_stored_notification_is_unchanged_in_a_left_to_right_element(api, db, flight, path):
    with_notification(db)
    html = api.get(path).text
    assert f'<pre dir="ltr">{htmllib.escape(NOTE_BODY)}</pre>' in html


def test_the_hebrew_note_is_above_the_notifications_in_hebrew_only(api, db, flight):
    with_notification(db)
    note = texts.t("demo.notes_english", "he")
    hebrew = api.get("/demo?lang=he").text
    english = api.get("/demo").text
    assert note in hebrew and note not in english
    assert hebrew.index(note) < hebrew.index('<pre dir="ltr">')


# ---------- the lists, labels and notices ----------


def test_the_hebrew_flight_table_has_the_hebrew_headers_and_the_route(api, db, flight):
    html = api.get("/demo?lang=he").text
    for key in ("demo.col.flight", "demo.col.route", "demo.col.departs", "demo.col.days", "demo.col.passengers"):
        assert texts.t(key, "he") in html
    assert texts.route("D", "TLV", "he") in html


def test_the_hebrew_time_buttons_are_the_hebrew_labels(api, flight):
    html = api.get("/demo?lang=he").text
    for minutes in TIME_CHANGES:
        assert texts.t(f"demo.time.{minutes}", "he") in html
    for minutes in TIMER_SHIFTS:
        assert texts.t(f"demo.timer.{minutes}", "he") in html


def test_the_hebrew_empty_tables_say_so(api):
    html = api.get("/demo?lang=he").text
    assert texts.t("demo.no_flights", "he") in html and texts.t("demo.no_cases", "he") in html


def test_the_english_labels_are_the_constants_in_demo_py():
    for minutes, label in TIME_CHANGES.items():
        assert texts.TEXTS[f"demo.time.{minutes}"].en == label
    for minutes, label in TIMER_SHIFTS.items():
        assert texts.TEXTS[f"demo.timer.{minutes}"].en == label
    for leg, label in LEG_LABELS.items():
        assert texts.TEXTS[f"demo.leg.{leg}"].en == label


@pytest.mark.parametrize("direction, airport", [("D", "TLV"), ("A", "TLV")])
def test_the_english_route_is_the_old_route_text(direction, airport):
    assert texts.route(direction, airport, "en") == route_text(direction, airport)


# ---------- the login, the password and the form token ----------


def test_the_hebrew_login_page_asks_for_the_password_with_the_same_headers(api, monkeypatch):
    set_aws(monkeypatch)
    response = api.get("/demo?lang=he")
    assert response.status_code == 401 and "WWW-Authenticate" in response.headers
    assert texts.t("demo.login.title", "he") in response.text and '<html lang="he" dir="rtl">' in response.text
    for name, value in PAGE_HEADERS.items():
        assert response.headers[name] == value


def test_the_hebrew_page_with_the_password_has_the_form_token_in_every_form(api, flight, monkeypatch):
    set_aws(monkeypatch)
    html = api.get("/demo?lang=he", headers=basic(KEY)).text
    forms = re.findall(r'<form method="post" action="([^"]*)"', html)
    tokens = re.findall(r'name="form_token" value="([0-9a-f]{64})"', html)
    assert len(forms) == 2 and len(tokens) == 2  # one row form and the timers form
    assert all("lang=he" in action for action in forms)


def test_a_hebrew_post_without_the_form_token_is_refused_in_hebrew(api, db, flight, suppliers, monkeypatch):
    set_aws(monkeypatch)
    response = api.post(
        "/demo/cancel?lang=he", data={"flight_id": str(flight)}, headers={**FORM, **basic(KEY)}, follow_redirects=False
    )
    assert response.status_code == 403 and texts.t("demo.refused.title", "he") in response.text
    assert suppliers.requests == []


# ---------- the preview shows the demo page from fixed data ----------


@pytest.fixture
def preview():
    spec = importlib.util.spec_from_file_location("preview_ui", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_preview_writes_the_demo_page_in_both_languages(preview, tmp_path):
    for lang in ("en", "he"):
        written = preview.render_demo(tmp_path, lang)
        assert [path.name for path in written] == [f"demo-{lang}.html"]
        html = strip_logo(written[0].read_text(encoding="utf-8"))
        assert f'lang="{lang}"' in html
        for needle in NEEDLES:
            assert needle not in html
    assert HEBREW.search((tmp_path / "demo-he.html").read_text(encoding="utf-8"))
    assert not HEBREW.search(without_switch((tmp_path / "demo-en.html").read_text(encoding="utf-8")))
