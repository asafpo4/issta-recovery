"""Tests for app/messages.py: the fixed text of the notification. No database, no model."""

from datetime import datetime, timezone
from decimal import Decimal

from app.messages import notification_text
from app.offers import AlternativeOffer, RefundOffer

LINK = "http://127.0.0.1:8000/offers/abc"


def alt(flight_number="6H563", compensation="0.00") -> AlternativeOffer:
    return AlternativeOffer(
        kind="ALTERNATIVE",
        flight_number=flight_number,
        direction="D",
        airport_code="ATH",
        scheduled_time=datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc),  # 12:00 in Israel
        hold_id=12,
        compensation_amount=Decimal(compensation),
        expires_at=datetime(2026, 12, 3, 7, 0, tzinfo=timezone.utc),  # 09:00 in Israel
    )


def refund(amount="1840.00", compensation="3060.00") -> RefundOffer:
    return RefundOffer(kind="REFUND", refund_amount=Decimal(amount), compensation_amount=Decimal(compensation))


def test_alternative_and_refund():
    text = notification_text([alt()], refund(compensation="0.00"), LINK)

    assert text == (
        "Your flight was cancelled.\n"
        "We are holding these alternatives for you:\n"
        "- Flight 6H563, Ben Gurion to ATH, 2026-12-03 12:00 (Israel time). "
        "Compensation: none owed. Held until 2026-12-03 09:00.\n"
        "Refund: 1,840.00 NIS. Compensation with the refund: none owed.\n"
        "Choose here: http://127.0.0.1:8000/offers/abc"
    )


def test_compensation_amount_is_shown_with_two_decimals_and_a_thousands_comma():
    text = notification_text([alt(compensation="3060.00")], refund(), LINK)

    assert "Compensation: 3,060.00 NIS." in text
    assert "Compensation with the refund: 3,060.00 NIS." in text


def test_an_arriving_flight_reads_from_the_airport_to_ben_gurion():
    arriving = alt().model_copy(update={"direction": "A"})

    assert "ATH to Ben Gurion" in notification_text([arriving], None, LINK)


def test_two_alternatives_are_two_lines_in_the_given_order():
    text = notification_text([alt("6H563"), alt("6H565")], None, LINK)

    lines = [line for line in text.splitlines() if line.startswith("- ")]
    assert [line.split(",")[0] for line in lines] == ["- Flight 6H563", "- Flight 6H565"]
    assert "Refund" not in text


def test_refund_only_asks_to_contact_a_representative_and_keeps_the_link():
    text = notification_text([], refund(), LINK)

    assert text == (
        "Your flight was cancelled.\n"
        "We could not find an alternative flight for you. Please contact an Issta representative.\n"
        "Refund: 1,840.00 NIS. Compensation with the refund: 3,060.00 NIS.\n"
        "You can choose the refund here: http://127.0.0.1:8000/offers/abc"
    )


def test_nothing_to_offer_is_only_the_contact_text_and_has_no_link():
    text = notification_text([], None, None)

    assert text == (
        "Your flight was cancelled.\n"
        "We could not prepare an offer for you. Please contact an Issta representative."
    )


def test_the_text_has_no_traveler_name_or_email():
    text = notification_text([alt()], refund(), LINK)

    assert "Test Traveler" not in text and "@" not in text
