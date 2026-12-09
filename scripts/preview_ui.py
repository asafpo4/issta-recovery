"""Writes every traveler page to a local HTML file, from fixed sample data. For looking at the design, not for tests.

No database, no network, no settings, no email: the samples are plain dictionaries of the shape that
`build_page` in trips-service gives to the templates. The pages are rendered by the same `render` the server uses.

Run from the repo root:
    uv run --project services/trips-service python scripts/preview_ui.py [--lang en] [--out preview/ui]

The default folder preview/ui is local only (preview/ is never committed). Open the files in a browser.
"""

import argparse
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "services" / "trips-service"))  # so `app` is importable from the repo root

from app.messages import (  # noqa: E402
    DELAY_5H_RIGHTS,
    KEEP_FLIGHT,
    compensation_text,
    format_money,
    format_nis,
    format_time,
    hotel_line,
    route_text,
)
from app.pages import (  # noqa: E402
    ALREADY_CHOSE_OTHER,
    EXPIRED,
    HOLD_ENDED,
    NOT_FOUND,
    UNAVAILABLE,
    render,
)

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


def _alternative(offer_id, number, direction, airport, hours_from_now, compensation="1200", **extra) -> dict:
    """One alternative as `_offer_view` makes it. direction is added for the arrival label of a later slice."""
    return {
        "id": offer_id,
        "kind": "ALTERNATIVE",
        "flight_number": number,
        "direction": direction,
        "route": route_text(direction, airport),
        "departs": format_time(NOW + timedelta(hours=hours_from_now)),
        "compensation": compensation_text(Decimal(compensation), False),
        "held_until": format_time(NOW + timedelta(hours=4)),
        "held": True,
        "hotel": "",
        "own_flight": False,
    } | extra


def _refund(offer_id=99, amount="3060", compensation="1200", hotel=None) -> dict:
    return {
        "id": offer_id,
        "kind": "REFUND",
        "amount": format_nis(Decimal(amount)),
        "compensation": format_money(Decimal(compensation)),
        "valid_until": format_time(NOW + timedelta(days=2)),
        "hotel": hotel_line(hotel),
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


def samples() -> dict[str, tuple[str, dict]]:
    """name -> (template, context). The names are the file names, so keep them stable."""
    first = _alternative(11, "6H 801", "D", "ATH", 30, hotel=hotel_line(HOTEL))
    second = _alternative(12, "6H 805", "D", "ATH", 52, compensation="0")
    ended = [{**first, "held": False}, {**second, "held": False}]
    own = _alternative(13, "6H 801", "D", "ATH", 9, own_flight=True)
    arrives = _alternative(14, "6H 802", "A", "ATH", 80)  # direction A: the time is the arrival in Israel
    pages = {
        "offers-two-alternatives": ("offers.html", _offers_context([first, second], _refund())),
        "offers-delay": (
            "offers.html",
            _offers_context(
                [second],
                _refund(compensation="0"),
                delayed=True,
                new_time=format_time(NOW + timedelta(hours=6)),
                explanation="\n".join([*DELAY_5H_RIGHTS, KEEP_FLIGHT]),
            ),
        ),
        "offers-hold-ended": ("offers.html", _offers_context(ended, _refund())),
        "offers-own-flight": ("offers.html", _offers_context([own, second], _refund(), late_by="9h 30m")),
        "offers-return-arrival": ("offers.html", _offers_context([arrives], _refund(amount="1530"))),
        "chosen-alternative": ("chosen.html", _chosen_context(first)),
        "chosen-refund": ("chosen.html", _chosen_context(_refund())),
    }
    # The error pages are the real constants of pages.py, so a changed text shows up here too.
    for name, page in {
        "error-not-found": NOT_FOUND,
        "error-expired": EXPIRED,
        "error-unavailable": UNAVAILABLE,
        "error-already-chose-other": ALREADY_CHOSE_OTHER,
        "error-hold-ended": HOLD_ENDED,
    }.items():
        pages[name] = (page.template, {**page.context, "demo_back": False})
    return pages


def render_all(out_dir: Path, lang: str = "en") -> list[Path]:
    """Write <name>-<lang>.html for every sample. lang is only in the file name and the context until the
    templates read it (slice 1). Returns the written paths."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, (template, context) in samples().items():
        path = out_dir / f"{name}-{lang}.html"
        path.write_text(render(template, {**context, "lang": lang}), encoding="utf-8")
        written.append(path)
    return written


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--lang", default="en", choices=["en", "he"])
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    args = parser.parse_args()
    for path in render_all(Path(args.out), args.lang):
        print(path)


if __name__ == "__main__":
    main()
