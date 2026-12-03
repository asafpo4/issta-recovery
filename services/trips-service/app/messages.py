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


def format_time(value: datetime) -> str:
    return value.astimezone(ISRAEL).strftime("%Y-%m-%d %H:%M")


def format_nis(amount: Decimal) -> str:
    # 3,060.00 NIS. Used for a refund, which is always a number.
    return f"{amount:,.2f} NIS"


def format_money(amount: Decimal) -> str:
    # A compensation: a zero is "none owed", not "0.00 NIS".
    return "none owed" if amount == 0 else format_nis(amount)


def route_text(direction: str, airport_code: str) -> str:
    # D = departs Ben Gurion, A = arrives at Ben Gurion.
    if direction == "D":
        return f"Ben Gurion to {airport_code}"
    return f"{airport_code} to Ben Gurion"


def _alternative_line(offer: AlternativeOffer) -> str:
    return (
        f"- Flight {offer.flight_number}, {route_text(offer.direction, offer.airport_code)}, "
        f"{format_time(offer.scheduled_time)} (Israel time). "
        f"Compensation: {format_money(offer.compensation_amount)}. Held until {format_time(offer.expires_at)}."
    )


def _refund_line(refund: RefundOffer) -> str:
    return (
        f"Refund: {format_nis(refund.refund_amount)}. "
        f"Compensation with the refund: {format_money(refund.compensation_amount)}."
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


def confirmation_text_alternative(
    flight_number: str, direction: str, airport_code: str, scheduled_time: datetime, compensation: Decimal
) -> str:
    """The notification when the traveler's alternative flight is confirmed."""
    return "\n".join(
        [
            "Your choice is confirmed.",
            f"Your new flight: Flight {flight_number}, {route_text(direction, airport_code)}, "
            f"{format_time(scheduled_time)} (Israel time). Your seats are confirmed.",
            f"Compensation: {format_money(compensation)}.",
        ]
    )


def confirmation_text_refund(refund_amount: Decimal, compensation: Decimal) -> str:
    """The notification when the traveler's refund is recorded."""
    return "\n".join(
        [
            "Your choice is confirmed.",
            f"Your booking is cancelled. Refund: {format_nis(refund_amount)}. "
            f"Compensation with the refund: {format_money(compensation)}.",
        ]
    )
