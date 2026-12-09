"""The fixed text of the notification. Code writes it, no model: the facts only (flights, amounts, link).

The text has no traveler name or email. Times are shown in Israel time (spec assumption 4).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:  # offers.py imports this file, so the models are only needed for the type hints
    from app.offers import AlternativeOffer, RefundOffer

ISRAEL = ZoneInfo("Asia/Jerusalem")
CONTACT = "Please contact an Issta representative."

# Slice 4 (Task 7): an email with the offer link also gets the same link for the Hebrew page, on the line after the
# English link. Added by trips-service around the text, never by agent-service or the model.
HEBREW_LINK_LABEL = "עברית (Hebrew): "


def with_hebrew_link(text: str, link: str | None) -> str:
    """The text with one Hebrew line right after the line that has the English link.

    No link, or a link that is not in the text (an email without an offer page), gives the text back unchanged.
    The line is a copy of the link with ?lang=he: same token, same base URL."""
    if not link:
        return text
    lines = text.split("\n")
    for index, line in enumerate(lines):
        if link in line:
            lines.insert(index + 1, f"{HEBREW_LINK_LABEL}{link}?lang=he")
            return "\n".join(lines)
    return text


def format_time(value: datetime) -> str:
    return value.astimezone(ISRAEL).strftime("%Y-%m-%d %H:%M")


def format_nis(amount: Decimal) -> str:
    # 3,060.00 NIS. Used for a refund, which is always a number.
    return f"{amount:,.2f} NIS"


def format_money(amount: Decimal) -> str:
    # A compensation: a zero is "none owed", not "0.00 NIS".
    return "none owed" if amount == 0 else format_nis(amount)


HALF_NOTE = " (half, under section 6(b))"  # after a compensation that is half


def compensation_text(amount: Decimal, half: bool) -> str:
    return format_money(amount) + (HALF_NOTE if half else "")


def route_text(direction: str, airport_code: str) -> str:
    # D = departs Ben Gurion, A = arrives at Ben Gurion.
    if direction == "D":
        return f"Ben Gurion to {airport_code}"
    return f"{airport_code} to Ben Gurion"


def _nights(count: int) -> str:
    return "1 night" if count == 1 else f"{count} nights"


def hotel_line(hotel: dict | None) -> str:
    """One sentence about the hotel for one offer, or "" (flight only, or an offer made before hotels).
    hotel is the stored JSON. Its "cost" is Issta's and is never used here."""
    if hotel is None:
        return ""
    returned = format_nis(Decimal(hotel["returned"]))
    if hotel["cancelled"]:
        return f"Hotel: cancelled. You get back {returned}."
    lost, extra = hotel["nights_lost"], hotel["extra_nights"]
    if hotel["late_arrival"]:
        late = "Hotel: we will tell the hotel that you arrive late."
        return f"{late} You get back {returned} for {_nights(lost)} you will not use." if lost else late
    if extra:
        verb = "night is" if extra == 1 else "nights are"
        return f"Hotel: {extra} extra {verb} added, at no cost to you."
    if lost:
        return f"Hotel: your stay ends {_nights(lost)} earlier. You get back {returned}."
    return "Hotel: no change."


HOTEL_CONTACT = (
    "We could not update your hotel booking. Please contact an Issta representative about your hotel."
)


def _refund_hotel(hotel: dict | None) -> list[str]:
    """The hotel line of the emails that say the refund can still be chosen."""
    return [f"With the refund: {hotel_line(hotel)}"] if hotel is not None else []


def _with_hotel(line: str, offer: AlternativeOffer | RefundOffer) -> str:
    sentence = hotel_line(None if offer.hotel is None else offer.hotel.model_dump(mode="json"))
    return f"{line} {sentence}" if sentence else line


OWN_FLIGHT = "This is your own flight, at its new time."


def duration_text(delay: timedelta) -> str:
    hours, minutes = divmod(int(delay.total_seconds() // 60), 60)
    return f"{hours}h {minutes}m" if minutes else f"{hours}h"


def late_cancel_header(delay: timedelta) -> list[str]:
    """For a delay of 8h or more, only when the delayed flight is really among the offers."""
    return [
        f"Your flight is delayed by {duration_text(delay)}.",
        "By law a delay of 8 hours or more counts as a cancellation. You can choose to fly on it.",
    ]


def _alternative_line(offer: AlternativeOffer, own: bool = False) -> str:
    return (
        f"- Flight {offer.flight_number}, {route_text(offer.direction, offer.airport_code)}, "
        f"{format_time(offer.scheduled_time)} (Israel time). "
        f"Compensation: {compensation_text(offer.compensation_amount, offer.half_compensation)}. Held until {format_time(offer.expires_at)}."
        + (f" {OWN_FLIGHT}" if own else "")
    )


def _refund_line(refund: RefundOffer) -> str:
    return (
        f"Refund: {format_nis(refund.refund_amount)}. "
        f"Compensation with the refund: {format_money(refund.compensation_amount)}."
    )


# The rights of a delay of 5h to under 8h (sections 7(a) and 7(b)). Fixed text, used in the email and on the page.
DELAY_5H_RIGHTS = (
    "Under section 7(a) of the Aviation Services Law (2012) you are entitled to food, drinks and communication.",
    "Under section 7(b), for a delay of 5 hours or more you may choose a refund or a replacement flight.",
    "If the replacement flight you choose departs the next day, you are also entitled to lodging and transport.",
)


# Added to a 5h delay's text only where the traveler can choose (offers and a refund). Not in the departed text.
KEEP_FLIGHT = "You can also keep your flight: do nothing and you fly at the new time. In that case there is no refund."


def delayed_header(flight_number: str, direction: str, airport_code: str, new_time: datetime) -> list[str]:
    return [
        f"Your flight {flight_number}, {route_text(direction, airport_code)}, is delayed.",
        f"New time: {format_time(new_time)} (Israel time).",
    ]


def departed_delay_text(flight_number: str, direction: str, airport_code: str, new_time: datetime) -> str:
    """A delay of 5h learned after the new departure time: the rights and a contact, no offers."""
    return "\n".join([*delayed_header(flight_number, direction, airport_code, new_time), *DELAY_5H_RIGHTS, CONTACT])


def notification_text(
    alternatives: list[AlternativeOffer],
    refund: RefundOffer | None,
    link: str | None,
    explanation: str | None = None,
    delayed: tuple[str, str, str, datetime] | None = None,
    own_flight: AlternativeOffer | None = None,
    own_delay: timedelta | None = None,
) -> str:
    """The body of the one notification of a case. link is None when the case has no offers.

    The explanation (the rights text, written by agent-service) goes after the facts and before the link, with a
    blank line on each side. A case with no offers has no link, so it gets no explanation.

    delayed = (flight number, direction, airport, new time) for a delay of 5h: the text says delayed, the fixed
    7(b) rights take the place of any explanation, and they are given also when there are no offers.

    own_flight = the alternative that is the traveler's own flight, delayed by own_delay (8h or more)."""
    lines = delayed_header(*delayed) if delayed else ["Your flight was cancelled."]
    if own_flight is not None:
        lines = late_cancel_header(own_delay)
    if delayed:
        # The keep-flight sentence only where there is something to choose.
        choice = [KEEP_FLIGHT] if alternatives or refund else []
        explanation = "\n".join([*DELAY_5H_RIGHTS, *choice])
    if alternatives:
        lines.append("We are holding these alternatives for you:")
        lines.extend(_with_hotel(_alternative_line(offer, offer is own_flight), offer) for offer in alternatives)
        if refund:
            lines.append(_with_hotel(_refund_line(refund), refund))
        link_line = f"Choose here: {link}"
    elif refund:
        lines.append(f"We could not find an alternative flight for you. {CONTACT}")
        lines.append(_with_hotel(_refund_line(refund), refund))
        link_line = f"You can choose the refund here: {link}"
    else:
        lines.append(f"We could not prepare an offer for you. {CONTACT}")
        if delayed:
            lines.extend(["", explanation])
        return "\n".join(lines)
    if explanation:
        lines.extend(["", explanation, ""])
    lines.append(link_line)
    return "\n".join(lines)


def expired_text(
    refund_amount: Decimal | None, compensation: Decimal | None, link: str | None, hotel: dict | None = None
) -> str:
    """The contact email when the held alternatives of a cancelled flight expired."""
    lines = ["Your flight was cancelled.", f"The replacement flights are no longer held. {CONTACT}"]
    if refund_amount is not None:
        lines.append(
            f"Refund: {format_nis(refund_amount)}. Compensation with the refund: {format_money(compensation)}."
        )
        lines.extend(_refund_hotel(hotel))
        lines.append(f"You can still choose the refund here: {link}")
    return "\n".join(lines)


def expired_delay_text(
    flight_number: str, direction: str, airport_code: str, new_time: datetime, link: str | None,
    hotel: dict | None = None,
) -> str:
    """The email when the held alternatives of a delayed flight expired. The traveler need not act."""
    lines = [
        *delayed_header(flight_number, direction, airport_code, new_time),
        "The replacement flights are no longer held.",
        f"You do not need to do anything: your flight departs at {format_time(new_time)} (Israel time).",
    ]
    if link:
        lines.extend(_refund_hotel(hotel))
        lines.append(f"If you prefer a refund, you can choose it until then: {link}")
    return "\n".join(lines)


CHOICE_FAILED = "We could not complete your choice of a replacement flight."


def failed_choice_text(
    refund_amount: Decimal | None, compensation: Decimal | None, link: str | None, hotel: dict | None = None
) -> str:
    """The contact email when a choice failed (a cancelled flight, or a delayed one that already left)."""
    lines = [f"{CHOICE_FAILED} {CONTACT}"]
    if link:
        lines.append(
            f"Refund: {format_nis(refund_amount)}. Compensation with the refund: {format_money(compensation)}."
        )
        lines.extend(_refund_hotel(hotel))
        lines.append(f"You can still choose the refund here: {link}")
    return "\n".join(lines)


def failed_delay_choice_text(
    flight_number: str, direction: str, airport_code: str, new_time: datetime, link: str | None,
    hotel: dict | None = None,
) -> str:
    """The email when a choice of a delayed traveler failed: the flight is kept, nothing is needed."""
    lines = [
        *delayed_header(flight_number, direction, airport_code, new_time),
        CHOICE_FAILED,
        f"You keep your flight and do not need to do anything: it departs at {format_time(new_time)} (Israel time).",
    ]
    if link:
        lines.extend(_refund_hotel(hotel))
        lines.append(f"If you prefer a refund, you can choose it until then: {link}")
    return "\n".join(lines)


def delay_no_answer_text(
    flight_number: str, direction: str, airport_code: str, new_time: datetime, departed: bool
) -> str:
    """The email of a delayed flight whose offers did not arrive in 10 minutes. No action is needed to keep the
    flight; for a refund the traveler contacts a representative (there is no link: no offers were stored)."""
    lines = [*delayed_header(flight_number, direction, airport_code, new_time), DELAY_5H_RIGHTS[0]]
    if not departed:
        lines.append("We could not prepare replacement flights for you.")
        lines.append(
            f"You do not need to do anything: your flight departs at {format_time(new_time)} (Israel time)."
        )
        lines.append("Under section 7(b), for a delay of 5 hours or more you may also choose a refund.")
        lines.append("For a refund, please contact an Issta representative.")
    return "\n".join(lines)


def conflict_text(flight_number: str, direction: str, airport_code: str, scheduled_time: datetime) -> str:
    """The notification when the feed disagrees on whether the flight is cancelled: no offers, no amounts."""
    return (
        f"We received conflicting reports about your flight {flight_number}, "
        f"{route_text(direction, airport_code)}, {format_time(scheduled_time)} (Israel time).\n{CONTACT}"
    )


def confirmation_text_alternative(
    flight_number: str, direction: str, airport_code: str, scheduled_time: datetime, compensation: Decimal,
    half: bool = False, hotel: dict | None = None,
) -> str:
    """The notification when the traveler's alternative flight is confirmed."""
    return "\n".join(
        [
            "Your choice is confirmed.",
            f"Your new flight: Flight {flight_number}, {route_text(direction, airport_code)}, "
            f"{format_time(scheduled_time)} (Israel time). Your seats are confirmed.",
            f"Compensation: {compensation_text(compensation, half)}.",
            *([hotel_line(hotel)] if hotel is not None else []),
        ]
    )


# A refund of the RETURN flight leaves the traveler without a flight home, maybe abroad. Fixed text: no address,
# no phone, no link (like the other contact lines in this file).
HOME_HELP = "If you need help getting home, please contact an Issta representative."


def confirmation_text_refund(
    refund_amount: Decimal,
    compensation: Decimal,
    delayed: bool = False,
    hotel: dict | None = None,
    return_leg: bool = False,
) -> str:
    """The notification when the traveler's refund is recorded. return_leg: the refunded flight is the return
    one, whatever the disruption type, so the last line says whom to contact to get home."""
    return "\n".join(
        [
            "Your choice is confirmed.",
            f"{'Your refund is recorded' if delayed else 'Your booking is cancelled'}. Refund: {format_nis(refund_amount)}. "
            f"Compensation with the refund: {format_money(compensation)}.",
            *([hotel_line(hotel)] if hotel is not None else []),
            *([HOME_HELP] if return_leg else []),
        ]
    )


def delay_2h_text(flight_number: str, direction: str, airport_code: str, new_time: datetime) -> str:
    """The rights text of a delay of 2h to under 5h. Fixed text: no model, no amounts."""
    return "\n".join(
        [
            f"Your flight {flight_number}, {route_text(direction, airport_code)}, is delayed.",
            f"New time: {format_time(new_time)} (Israel time).",
            "Under section 7(a) of the Aviation Services Law (2012), a delay of 2 hours or more entitles you to food, drinks and communication.",
        ]
    )


def early_text(
    flight_number: str, direction: str, airport_code: str, new_time: datetime, scheduled_time: datetime
) -> str:
    """The rights text of a departure more than 5h early. Section 8(b) and the compensation in the contact
    line only when it is brought forward by MORE than 8 hours (exactly 8 hours is not more). No amounts."""
    lines = [
        f"Your flight {flight_number}, {route_text(direction, airport_code)}, now departs earlier than planned.",
        f"New time: {format_time(new_time)} (Israel time).",
        "Under section 8(a) of the Aviation Services Law (2012): if it is brought forward by more than 5 hours "
        "and you were told less than 14 days before the original time, you may be entitled to a refund or a replacement flight.",
    ]
    if scheduled_time - new_time > timedelta(hours=8):
        lines.append("Under section 8(b), if it is brought forward by more than 8 hours, compensation may also be owed.")
        lines.append("Please contact an Issta representative for a refund, a replacement flight or compensation.")
    else:
        lines.append("Please contact an Issta representative for a refund or a replacement flight.")
    return "\n".join(lines)


def cancel_notice_text(flight_number: str, direction: str, airport_code: str) -> str:
    """Sent once per case when a cancellation follows an early departure or a delay of 5h."""
    return "\n".join(
        [
            f"Your flight {flight_number}, {route_text(direction, airport_code)}, is cancelled.",
            "Compensation may be owed. Please contact an Issta representative.",
        ]
    )
