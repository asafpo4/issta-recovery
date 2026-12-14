"""PR 19 design, slice A: the logo and the footer on every page, the new colors, the CSP with img-src data:, and
the demo buttons (slice B). No network and no database: the pages are the preview script's samples, rendered by
the server's own render(). The check of the CSS is text-only."""

import base64
import importlib.util
import re
from pathlib import Path

import pytest

from app.pages import LOGO_DATA_URI, PAGE_HEADERS, TEMPLATES_DIR

REPO = Path(__file__).resolve().parents[3]
PREVIEW = REPO / "scripts" / "preview_ui.py"
LOGO_FILE = TEMPLATES_DIR / "logo.png"
CSS = (TEMPLATES_DIR / "ui.css").read_text(encoding="utf-8")
LOGO_TAG = '<img class="logo" src="data:image/png;base64,'


def contrast(first: str, second: str) -> float:
    """The WCAG contrast ratio of two #rrggbb colors (1 to 21)."""

    def luminance(color: str) -> float:
        channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.fixture(scope="module")
def preview():
    spec = importlib.util.spec_from_file_location("preview_ui", PREVIEW)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def pages(preview, tmp_path_factory):
    """Every sample page: {"en": {name: html}, "he": {name: html}}."""
    result = {}
    for lang in ("en", "he"):
        out = tmp_path_factory.mktemp(f"design-{lang}")
        preview.render_all(out, lang)
        preview.render_demo(out, lang)
        result[lang] = {p.name.removesuffix(f"-{lang}.html"): p.read_text(encoding="utf-8") for p in out.glob("*.html")}
    return result


# ---------- the logo and the footer ----------


@pytest.mark.parametrize("lang", ["en", "he"])
def test_every_page_has_the_logo_with_alt_text(pages, lang):
    for name, html in pages[lang].items():
        assert LOGO_TAG in html, f"{name}-{lang} has no logo"
        assert 'alt="Issta"' in html, f"{name}-{lang} has no alt text"


@pytest.mark.parametrize("lang", ["en", "he"])
def test_every_page_has_the_footer(pages, lang):
    footer = "Course project demo" if lang == "en" else "הדגמה של פרויקט קורס"
    for name, html in pages[lang].items():
        assert f'class="footer"' in html and footer in html, f"{name}-{lang} has no footer"


def test_the_logo_data_uri_is_the_logo_file():
    prefix = "data:image/png;base64,"
    assert LOGO_DATA_URI.startswith(prefix)
    assert base64.b64decode(LOGO_DATA_URI[len(prefix) :]) == LOGO_FILE.read_bytes()


def test_the_logo_helper_removes_only_the_logo_tag():
    # Any other <img> still counts as an image, so the outside-resource checks keep working.
    from tests.helpers import LOGO_TAG, strip_logo

    other = '<img src="https://example.com/a.png">'
    assert strip_logo(LOGO_TAG + other) == other
    assert strip_logo(other) == other


def test_the_logo_file_is_the_one_in_the_repo():
    # 500 x 125 pixels, the size the brief names: the PNG header holds the width and height.
    header = LOGO_FILE.read_bytes()[16:24]
    assert int.from_bytes(header[:4], "big") == 500 and int.from_bytes(header[4:], "big") == 125


# ---------- the content security policy ----------


def test_csp_allows_only_the_data_image_and_nothing_else_new():
    assert PAGE_HEADERS["Content-Security-Policy"] == (
        "default-src 'none'; style-src 'unsafe-inline'; img-src data:; form-action 'self'; frame-ancestors 'none'"
    )


# ---------- the look ----------


@pytest.mark.parametrize(
    "token",
    ["#f5f5f7", "#ffffff", "#1d1d1f", "#6e6e73", "#02882f", "#017a29", "#30d158", "#0b2e15", "border-radius: 999px"],
)
def test_the_stylesheet_has_the_brief_colors_and_pill_buttons(token):
    assert token in CSS


def test_the_dark_mode_is_in_the_stylesheet():
    assert "@media (prefers-color-scheme: dark)" in CSS


def test_the_stylesheet_uses_no_physical_left_or_right():
    # Pages also run right to left in Hebrew, so only start and end are allowed. Comments are not checked.
    code = re.sub(r"/\*.*?\*/", "", CSS, flags=re.DOTALL)
    assert not re.search(r"\b(left|right)\s*:", code)
    assert not re.search(r"-(left|right)\b", code)


@pytest.mark.parametrize(
    ("foreground", "background", "minimum"),
    [
        ("#ffffff", "#02882f", 4.5),  # white text on the green button
        ("#017a29", "#f5f5f7", 4.5),  # a green link on the page background
        ("#1d1d1f", "#f5f5f7", 4.5),  # text on the page background
        ("#6e6e73", "#f5f5f7", 4.5),  # muted text on the page background
        ("#0b2e15", "#30d158", 4.5),  # dark mode: the button text on the green button
        ("#30d158", "#1c1c1e", 4.5),  # dark mode: the green link on a card
        ("#a1a1a6", "#1c1c1e", 4.5),  # dark mode: muted text on a card
    ],
)
def test_contrast_is_readable(foreground, background, minimum):
    assert contrast(foreground, background) >= minimum


def test_the_logo_keeps_a_white_box_in_dark_mode():
    assert re.search(r"\.logo\s*\{[^}]*background:\s*#ffffff", CSS)
    assert re.search(r"\.logo\s*\{[^}]*border-radius", CSS)


# ---------- the demo buttons (slice B) ----------


def test_the_demo_buttons_have_one_style(pages):
    # Cancel and the delay buttons look the same: no primary class on the demo page.
    assert 'class="primary"' not in pages["en"]["demo"]
    assert 'class="primary"' not in pages["he"]["demo"]
