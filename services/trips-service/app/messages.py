"""The fixed text of the notification. Code writes it, no model: the facts only (flights, amounts, link).

The text has no traveler name or email. Times are shown in Israel time (spec assumption 4).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:  # offers.py imports this file, so the models are only needed for the type hints
    from app.offers import AlternativeOffer, RefundOffer

ISRAEL = ZoneInfo("Asia/Jerusalem")
CONTACT = "Please contact an Issta representative."


def _time(value: datetime) -> str:
    return value.astimezone(ISRAEL).strftime("%Y-%m-%d %H:%M")


def _money(amount: Decimal) -> str:
    # 3,060.00 NIS. A zero compensation is "none owed", not "0.00 NIS".
    return "none owed" if amount == 0 else f"{amount:,.2f} NIS"


def _route(offer: AlternativeOffer) -> str:
    # D = departs Ben Gurion, A = arrives at Ben Gurion.
    if offer.direction == "D":
        return f"Ben Gurion to {offer.airport_code}"
    return f"{offer.airport_code} to Ben Gurion"


def _alternative_line(offer: AlternativeOffer) -> str:
    return (
        f"- Flight {offer.flight_number}, {_route(offer)}, {_time(offer.scheduled_time)} (Israel time). "
        f"Compensation: {_money(offer.compensation_amount)}. Held until {_time(offer.expires_at)}."
    )


def _refund_line(refund: RefundOffer) -> str:
    return (
        f"Refund: {refund.refund_amount:,.2f} NIS. "
        f"Compensation with the refund: {_money(refund.compensation_amount)}."
    )


def notification_text(alternatives: list[AlternativeOffer], refund: RefundOffer | None, link: str | None) -> str:
    """The body of the one notification of a case. link is None when the case has no offers."""
    lines = ["Your flight was cancelled."]
    if alternatives:
        lines.append("We are holding these alternatives for you:")
        lines.extend(_alternative_line(offer) for offer in alternatives)
        if refund:
            lines.append(_refund_line(refund))
        lines.append(f"Choose here: {link}")
    elif refund:
        lines.append(f"We could not find an alternative flight for you. {CONTACT}")
        lines.append(_refund_line(refund))
        lines.append(f"You can choose the refund here: {link}")
    else:
        lines.append(f"We could not prepare an offer for you. {CONTACT}")
    return "\n".join(lines)
