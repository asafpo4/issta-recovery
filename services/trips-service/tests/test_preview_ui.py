"""PR 19, slice 0: the pure render() and the preview script that writes every traveler page to local HTML files.

No database, no network: the script renders fixed sample data through the same templates the server uses.
"""

import importlib.util
from pathlib import Path

import pytest

from app.pages import EXPIRED, PAGE_HEADERS, render, render_page

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "preview_ui.py"

# One file per page. The names are the contract with the user's screenshot step.
EXPECTED_NAMES = {
    "offers-two-alternatives",
    "offers-delay",
    "offers-hold-ended",
    "offers-own-flight",
    "offers-return-arrival",
    "chosen-alternative",
    "chosen-refund",
    "confirm-alternative",
    "confirm-refund",
    "error-not-found",
    "error-expired",
    "error-unavailable",
    "error-already-chose-other",
    "error-hold-ended",
}


@pytest.fixture(scope="module")
def preview():
    spec = importlib.util.spec_from_file_location("preview_ui", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------- render() ----------


def test_render_is_pure_and_returns_text():
    html = render("message.html", {"title": "Offer expired", "text": "This offer has expired.", "demo_back": False})
    assert isinstance(html, str)
    assert "Offer expired" in html and "This offer has expired." in html


def test_render_escapes_values():
    html = render("message.html", {"title": "<b>x</b>", "text": "t", "demo_back": False})
    assert "<b>x</b>" not in html and "&lt;b&gt;" in html


def test_render_page_gives_the_same_html_with_the_page_headers():
    response = render_page(EXPIRED)
    assert response.status_code == 410
    assert response.body.decode() == render(EXPIRED.template, {**EXPIRED.context, "demo_back": True})
    for name, value in PAGE_HEADERS.items():
        assert response.headers[name] == value


# ---------- the preview script ----------


def test_the_script_writes_every_page_as_non_empty_html(preview, tmp_path):
    written = preview.render_all(tmp_path, "en")
    assert {path.name for path in written} == {f"{name}-en.html" for name in EXPECTED_NAMES}
    for path in written:
        text = path.read_text(encoding="utf-8")
        assert text.lower().startswith("<!doctype html>"), path.name
        assert text.rstrip().endswith("</html>"), path.name
        assert len(text) > 300, path.name


def test_the_language_is_a_parameter_of_the_file_name(preview, tmp_path):
    written = preview.render_all(tmp_path, "he")
    assert {path.name for path in written} == {f"{name}-he.html" for name in EXPECTED_NAMES}


def test_the_samples_cover_the_cases_the_user_asked_for(preview, tmp_path):
    preview.render_all(tmp_path, "en")
    page = lambda name: (tmp_path / f"{name}-en.html").read_text(encoding="utf-8")  # noqa: E731
    assert page("offers-two-alternatives").count("Choose this flight") == 2
    assert "Choose the refund" in page("offers-two-alternatives")
    assert "Your flight is delayed" in page("offers-delay")
    assert "This hold ended" in page("offers-hold-ended")
    assert "This is your own flight, at its new time." in page("offers-own-flight")
    assert "Ben Gurion" in page("offers-return-arrival")
    assert "Your choice is confirmed" in page("chosen-alternative")
    assert "Refund:" in page("chosen-refund")


def test_the_script_never_needs_settings_or_a_database(preview, tmp_path, monkeypatch):
    # The preview runs on a laptop with no .env: it must not read the settings.
    monkeypatch.setattr("app.pages.get_settings", lambda: (_ for _ in ()).throw(AssertionError("settings read")))
    preview.render_all(tmp_path, "en")


def test_the_script_has_no_network_import():
    text = SCRIPT.read_text(encoding="utf-8")
    for word in ("httpx", "requests", "boto3", "psycopg", "urllib.request"):
        assert word not in text
