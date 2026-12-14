"""Writes every traveler page to a local HTML file, from fixed sample data. For looking at the design, not for tests.

No database, no network, no settings, no email: the samples are plain dictionaries of the shape that
`build_page` in trips-service gives to the templates. The pages are rendered by the same `render` the server uses.

Run from the repo root:
    uv run --project services/trips-service python scripts/preview_ui.py [--lang en|he|both] [--out preview/ui]

The default folder preview/ui is local only (preview/ is never committed). Open the files in a browser.
Each page is written in English (<name>-en.html) and in Hebrew (<name>-he.html).
"""

import argparse
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "services" / "trips-service"))  # so `app` is importable from the repo root

from app import texts  # noqa: E402
from app.email_html import build_html  # noqa: E402
from app.messages import DELAY_5H_RIGHTS, KEEP_FLIGHT, format_time  # noqa: E402
from app.demo import group_by_day  # noqa: E402
from app.messages import confirmation_text_alternative, notification_text, with_hebrew_link  # noqa: E402
from app.pages import (  # noqa: E402
    ALREADY_CHOSE_OTHER,
    EXPIRED,
    HOLD_ENDED,
    LOGO_DATA_URI,
    NOT_FOUND,
    UNAVAILABLE,
    render,
)
from app.route_map import build_map  # noqa: E402

DEFAULT_OUT = REPO / "preview" / "ui"
# A fixed moment, so two runs give the same files.
NOW = datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc)
TOKEN = "A" * 43  # the right shape, not a real token
RIGHTS = (
    "About your rights\n"
    "Your flight was cancelled by the airline.\n"
    "Under the Aviation Services Law (Compensation and Assistance), 2012, you may choose a refund of your ticket "
    "or a replacement flight (section 6(a)(2)).\n"
    "You are also entitled to compensation wherever a sum is listed above (section 6(a)(3), Schedule 1).\n"
    "No compensation is owed if you were told early enough, or if the replacement flight leaves and lands "
    "close enough to the original times (section 6(c)).\n"
    "The amounts and flights in this message were calculated by Issta's system from your booking."
)
HOTEL = {"returned": "0", "cancelled": False, "nights_lost": 0, "extra_nights": 1, "late_arrival": False}


def _alternative(lang, offer_id, number, direction, airport, hours_from_now, compensation="1200", **extra) -> dict:
    """One alternative as `_offer_view` makes it, in `lang`. direction is added for the arrival label of a later slice."""
    return {
        "id": offer_id,
        "kind": "ALTERNATIVE",
        "flight_number": number,
        "direction": direction,
        "route": texts.route(direction, airport, lang),
        "departs": format_time(NOW + timedelta(hours=hours_from_now)),
        "compensation": texts.compensation(Decimal(compensation), False, lang),
        "held_until": format_time(NOW + timedelta(hours=4)),
        "held": True,
        "hotel": "",
        "own_flight": False,
    } | extra


def _refund(lang, offer_id=99, amount="3060", compensation="1200", hotel=None) -> dict:
    return {
        "id": offer_id,
        "kind": "REFUND",
        "amount": texts.money(Decimal(amount), lang),
        "compensation": texts.money_or_none(Decimal(compensation), lang),
        "valid_until": format_time(NOW + timedelta(days=2)),
        "hotel": texts.hotel_text(hotel, lang),
    }


def _offers_context(alternatives, refund, **extra) -> dict:
    return {
        "token": TOKEN,
        "alternatives": alternatives,
        "refund": refund,
        "explanation": RIGHTS,
        "delayed": False,
        "late_by": None,
        "new_time": None,
        "demo_back": False,
    } | extra


def _chosen_context(chosen, **extra) -> dict:
    return {
        "done": True,
        "chosen": chosen,
        "token": TOKEN,
        "delayed": False,
        "hotel_contact": None,
        "demo_back": False,
    } | extra


def samples(lang: str = "en") -> dict[str, tuple[str, dict]]:
    """name -> (template, context), in `lang`. The names are the file names, so keep them stable."""
    first = _alternative(lang, 11, "6H 801", "D", "ATH", 30, hotel=texts.hotel_text(HOTEL, lang))
    second = _alternative(lang, 12, "6H 805", "D", "ATH", 52, compensation="0")
    ended = [{**first, "held": False}, {**second, "held": False}]
    own = _alternative(lang, 13, "6H 801", "D", "ATH", 9, own_flight=True)
    arrives = _alternative(lang, 14, "6H 802", "A", "ATH", 80)  # direction A: the time is the arrival in Israel
    pages = {
        "offers-two-alternatives": ("offers.html", _offers_context([first, second], _refund(lang))),
        "offers-delay": (
            "offers.html",
            _offers_context(
                [second],
                _refund(lang, compensation="0"),
                delayed=True,
                new_time=format_time(NOW + timedelta(hours=6)),
                explanation="\n".join([*DELAY_5H_RIGHTS, KEEP_FLIGHT]),
            ),
        ),
        "offers-hold-ended": ("offers.html", _offers_context(ended, _refund(lang))),
        "offers-own-flight": (
            "offers.html",
            _offers_context([own, second], _refund(lang), late_by=texts.duration(timedelta(hours=9, minutes=30), lang)),
        ),
        "offers-return-arrival": ("offers.html", _offers_context([arrives], _refund(lang, amount="1530"))),
        "chosen-alternative": ("chosen.html", _chosen_context(first)),
        "chosen-refund": ("chosen.html", _chosen_context(_refund(lang))),
        # The confirm page (slice 2a): one alternative, then the refund.
        "confirm-alternative": ("confirm.html", {"token": TOKEN, "offer": first, "demo_back": False}),
        "confirm-refund": ("confirm.html", {"token": TOKEN, "offer": _refund(lang), "demo_back": False}),
    }
    # The error pages are the real constants of pages.py, so a changed text shows up here too.
    for name, page in {
        "error-not-found": NOT_FOUND,
        "error-expired": EXPIRED,
        "error-unavailable": UNAVAILABLE,
        "error-already-chose-other": ALREADY_CHOSE_OTHER,
        "error-hold-ended": HOLD_ENDED,
    }.items():
        pages[name] = (page.template, {**page.context, "demo_back": False, "token": TOKEN})
    # The Hebrew rights block (slice 1b-2): the fixed text of the page's situation. Not used in English mode.
    default = texts.rights_text(lang, texts.Situation("outbound", True, True))
    for template, context in pages.values():
        if template == "offers.html":
            context.setdefault("rights_text", default)
    pages["offers-delay"][1]["rights_text"] = texts.rights_text(lang, delayed=True)
    return pages


def rights_samples(lang: str = "en") -> dict[str, tuple[str, dict]]:
    """One offers page per situation of the rights text (leg x alternatives x compensation owed) and one delay.
    In English the page shows the template text (what agent-service stores); in Hebrew the fixed Hebrew text."""
    pages = {}
    for leg in ("outbound", "return"):
        for alternatives in (True, False):
            for owed in (True, False):
                situation = texts.Situation(leg, alternatives, owed)
                compensation = "1200" if owed else "0"
                cards = [_alternative(lang, 21, "6H 801", "D", "ATH", 30, compensation=compensation)] if alternatives else []
                name = f"rights-{leg}-{'alternatives' if alternatives else 'no-alternatives'}-{'owed' if owed else 'none-owed'}"
                pages[name] = (
                    "offers.html",
                    _offers_context(
                        cards,
                        _refund(lang, amount="1530" if leg == "return" else "3060", compensation=compensation),
                        explanation=texts.rights_text("en", situation),
                        rights_text=texts.rights_text(lang, situation),
                    ),
                )
    delayed = _alternative(lang, 22, "6H 805", "D", "ATH", 52, compensation="0")
    pages["rights-delay"] = (
        "offers.html",
        _offers_context(
            [delayed],
            _refund(lang, compensation="0"),
            delayed=True,
            new_time=format_time(NOW + timedelta(hours=6)),
            explanation="\n".join([*DELAY_5H_RIGHTS, KEEP_FLIGHT]),
            rights_text=texts.rights_text(lang, delayed=True),
        ),
    )
    return pages


def hint_samples(lang: str = "en") -> dict[str, tuple[str, dict]]:
    """Slice 2b: a finished choice with the calendar link and the print sentence, and the offers page with two
    held alternatives (the suggested chip and the time left). Kept apart from samples() so those names stay."""
    soon = lambda minutes: format_time(NOW + timedelta(minutes=minutes))  # noqa: E731
    first = _alternative(lang, 31, "6H 801", "D", "ATH", 30, held_until=soon(42), time_left=texts.time_left(timedelta(minutes=42), lang))
    second = _alternative(lang, 32, "6H 805", "D", "ATH", 52, compensation="0", held_until=soon(180), time_left=texts.time_left(timedelta(hours=3), lang))
    return {
        "hint-chosen-calendar": ("chosen.html", _chosen_context(first)),
        "hint-offers-time-left": ("offers.html", _offers_context(
            [first, second], _refund(lang), recommended_id=31,
            rights_text=texts.rights_text(lang, texts.Situation("outbound", True, True)))),
        "hint-confirm-time-left": ("confirm.html", {"token": TOKEN, "offer": first, "demo_back": False}),
    }


def render_hints(out_dir: Path, lang: str = "en") -> list[Path]:
    """Write hint-<name>-<lang>.html for the slice 2b samples. Returns the written paths."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, (template, context) in hint_samples(lang).items():
        path = out_dir / f"{name}-{lang}.html"
        path.write_text(render(template, {**context, "lang": lang, "traveler": True}), encoding="utf-8")
        written.append(path)
    return written


def demo_samples(lang: str = "en") -> dict[str, tuple[str, dict]]:
    """The demo page from fixed data (what demo.load_demo gives the template). No
    database: the days, the map, the labels and the routes come from the server's own functions. The link is relative
    here, so no external address is shown."""
    # (number, airport, leg, days ahead, hours after NOW, passengers)
    table = [("569", "ATH", "outbound", 0, 4, 6), ("886", "BUS", "return", 0, 6, 4), ("583", "LCA", "outbound", 0, 8, 9),
             ("561", "ATH", "outbound", 0, 9, 7), ("347", "FCO", "outbound", 0, 10, 8), ("201", "PRG", "return", 0, 11, 2),
             ("301", "BUD", "outbound", 0, 11, 3), ("411", "LTN", "outbound", 0, 12, 1), ("565", "ATH", "outbound", 1, 1, 5),
             ("584", "LCA", "return", 1, 6, 4), ("775", "BER", "outbound", 1, 8, 2), ("990", "BGY", "outbound", 2, 3, 3),
             ("562", "ATH", "return", 3, 5, 6)]
    flights = [{"id": int(number), "flight_number": number, "airport_code": airport, "leg": leg,
                "leg_label": texts.t("demo.leg." + leg, lang), "direction": "D" if leg == "outbound" else "A",
                "scheduled_time": NOW + timedelta(days=days, hours=hours), "passengers": passengers}
               for number, airport, leg, days, hours, passengers in table]
    today = {}
    for number, airport, leg, days, hours, passengers in table:
        if days == 0:
            today[airport] = today.get(airport, 0) + 1
    cases = [{"id": 62, "status": "OFFERED", "chip": "chip-warn", "flight_number": "566", "link": f"/offers/{TOKEN}"},
             {"id": 61, "status": "CONTACT", "chip": "chip-danger", "flight_number": "566", "link": None},
             {"id": 60, "status": "DONE", "chip": "chip-ok", "flight_number": "884", "link": f"/offers/{TOKEN}"}]
    tiles = [(8, texts.t("demo.tile.today", lang)), (3, texts.t("demo.tile.tomorrow", lang)),
             (1, texts.t("demo.tile.waiting", lang)), (1, texts.t("demo.tile.agent", lang))]
    base = {"days": group_by_day(flights, NOW, lang), "tiles": tiles, "map": build_map(today, lang), "cases": cases,
            "time_changes": {minutes: texts.t(f"demo.time.{minutes}", lang) for minutes in (180, 360, 540, -360)},
            "timer_shifts": {minutes: texts.t(f"demo.timer.{minutes}", lang) for minutes in (0, 11, 1500)},
            "local": True, "form_token": None, "switch": True, "q": "", "searching": False}
    return {"demo": ("demo.html", base)}


def render_demo(out_dir: Path, lang: str = "en") -> list[Path]:
    """Write demo-<lang>.html, the presenter page, from the fixed samples. Returns the written paths."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, (template, context) in demo_samples(lang).items():
        path = out_dir / f"{name}-{lang}.html"
        path.write_text(render(template, {**context, "lang": lang}), encoding="utf-8")
        written.append(path)
    return written


def email_samples() -> dict[str, str]:
    """name -> the text body of a notification, made by the same functions that write the stored ones."""
    departs, held = NOW + timedelta(hours=30), NOW + timedelta(hours=4)
    alternative = SimpleNamespace(
        flight_number="6H 801", direction="D", airport_code="ATH", scheduled_time=departs,
        compensation_amount=Decimal("1200"), half_compensation=False, expires_at=held, hotel=None,
    )
    refund = SimpleNamespace(refund_amount=Decimal("3060"), compensation_amount=Decimal("1200"), hotel=None)
    link = f"https://example.invalid/offers/{TOKEN}"
    offers = with_hebrew_link(notification_text([alternative], refund, link, RIGHTS), link)
    confirmed = confirmation_text_alternative("6H 801", "D", "ATH", departs, Decimal("1200"))
    return {"email-offers": offers, "email-confirmation": confirmed}


def render_email(out_dir: Path) -> list[Path]:
    """Write email-<name>-en.html: the HTML part of an email. Emails are in English only. The logo is a data: URI
    here, because a browser has no attachment to show."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, body in email_samples().items():
        path = out_dir / f"{name}-en.html"
        path.write_text(build_html(body, logo_src=LOGO_DATA_URI), encoding="utf-8")
        written.append(path)
    return written


def render_all(out_dir: Path, lang: str = "en") -> list[Path]:
    """Write <name>-<lang>.html for every sample, in `lang`. Returns the written paths."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, (template, context) in samples(lang).items():
        path = out_dir / f"{name}-{lang}.html"
        # Every sample is a traveler page, so it gets the language switch as the server gives it.
        path.write_text(render(template, {**context, "lang": lang, "traveler": True}), encoding="utf-8")
        written.append(path)
    return written


def render_rights(out_dir: Path, lang: str = "en") -> list[Path]:
    """Write rights-<situation>-<lang>.html for the eight situations and the delay. Returns the written paths."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, (template, context) in rights_samples(lang).items():
        path = out_dir / f"{name}-{lang}.html"
        path.write_text(render(template, {**context, "lang": lang, "traveler": True}), encoding="utf-8")
        written.append(path)
    return written


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--lang", default="both", choices=["en", "he", "both"])
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    args = parser.parse_args()
    for lang in ("en", "he") if args.lang == "both" else (args.lang,):
        for path in [*render_all(Path(args.out), lang), *render_rights(Path(args.out), lang), *render_hints(Path(args.out), lang), *render_demo(Path(args.out), lang)]:
            print(path)
    for path in render_email(Path(args.out)):
        print(path)


if __name__ == "__main__":
    main()
