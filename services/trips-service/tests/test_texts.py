"""PR 19, slice 1b-1: the text table of the traveler pages (English and Hebrew) and its helpers.

The English side must equal what the pages said before this slice. The English texts that exist as constants
or functions in messages.py are checked against them, so the table cannot drift from the emails.
"""

import logging
import string
from datetime import timedelta
from decimal import Decimal

import pytest

from app import messages
from app.texts import TEXTS, ltr, lang_of, money, money_or_none, compensation, route, hotel_text, duration, nights, t, page_url

# The Hebrew sentences that talk about law, money rights or compensation. Each one needs a human check (review=True).
REVIEW_KEYS = {
    "late_cancel", "compensation_line", "refund_line", "refund_compensation", "none_owed", "half_note",
    "keep_flight", "chosen.refund_recorded", "hotel.cancelled", "hotel.late_lost", "hotel.lost", "hotel.extra_one",
    "hotel.extra_many",
}


def fields(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


# ---------- the table ----------


def test_every_key_has_english_hebrew_and_a_review_flag():
    assert TEXTS, "the table is empty"
    for key, entry in TEXTS.items():
        assert entry.en.strip(), key
        assert entry.he.strip(), key
        assert isinstance(entry.review, bool), key


def test_the_placeholders_are_the_same_in_both_languages():
    for key, entry in TEXTS.items():
        assert fields(entry.en) == fields(entry.he), key


def test_the_review_flags_are_on_the_law_money_and_compensation_sentences():
    for key in REVIEW_KEYS:
        assert TEXTS[key].review, key
    for key in ("error.not_found.text", "offers.choose_flight", "offers.hold_ended", "switch"):
        assert not TEXTS[key].review, key


# ---------- the English side is the old English ----------


def test_the_shared_english_texts_are_the_messages_constants():
    assert t("hotel_contact", "en") == messages.HOTEL_CONTACT
    assert t("own_flight", "en") == messages.OWN_FLIGHT
    assert t("keep_flight", "en") == messages.KEEP_FLIGHT
    assert t("half_note", "en") == messages.HALF_NOTE


def test_the_english_none_owed_and_late_cancel_sentence_are_the_messages_text():
    assert t("none_owed", "en") == messages.format_money(Decimal("0"))
    late = messages.late_cancel_header(timedelta(hours=8))[1]
    assert t("late_cancel", "en") == late


HOTEL_CASES = [
    None,
    {"returned": "0", "cancelled": False, "nights_lost": 0, "extra_nights": 0, "late_arrival": False},
    {"returned": "1530.00", "cancelled": True, "nights_lost": 0, "extra_nights": 0, "late_arrival": False},
    {"returned": "0", "cancelled": False, "nights_lost": 0, "extra_nights": 0, "late_arrival": True},
    {"returned": "120.00", "cancelled": False, "nights_lost": 2, "extra_nights": 0, "late_arrival": True},
    {"returned": "0", "cancelled": False, "nights_lost": 0, "extra_nights": 1, "late_arrival": False},
    {"returned": "0", "cancelled": False, "nights_lost": 0, "extra_nights": 3, "late_arrival": False},
    {"returned": "60.00", "cancelled": False, "nights_lost": 1, "extra_nights": 0, "late_arrival": False},
    {"returned": "60.00", "cancelled": False, "nights_lost": 3, "extra_nights": 0, "late_arrival": False},
]


@pytest.mark.parametrize("hotel", HOTEL_CASES)
def test_the_english_hotel_sentence_is_the_messages_sentence(hotel):
    assert hotel_text(hotel, "en") == messages.hotel_line(hotel)


def test_the_english_route_money_compensation_and_duration_are_the_messages_text():
    assert route("D", "ATH", "en") == messages.route_text("D", "ATH")
    assert route("A", "ATH", "en") == messages.route_text("A", "ATH")
    assert money(Decimal("3060"), "en") == messages.format_nis(Decimal("3060"))
    assert money_or_none(Decimal("0"), "en") == messages.format_money(Decimal("0"))
    for half in (False, True):
        assert compensation(Decimal("1200"), half, "en") == messages.compensation_text(Decimal("1200"), half)
    for delay in (timedelta(hours=9, minutes=30), timedelta(hours=2), timedelta(hours=8, minutes=5)):
        assert duration(delay, "en") == messages.duration_text(delay)
    assert nights(1, "en") == "1 night" and nights(4, "en") == "4 nights"


# ---------- the Hebrew helpers ----------


def test_hebrew_nights_are_singular_for_one_and_plural_after():
    assert nights(1, "he") == "לילה אחד"
    assert nights(2, "he") == "2 לילות"


def test_hebrew_money_is_shekel_and_wrapped_for_direction():
    assert money(Decimal("3060"), "he") == "<bdi>3,060.00 ₪</bdi>"
    assert money_or_none(Decimal("0"), "he") == t("none_owed", "he")


def test_ltr_wraps_only_in_hebrew_and_escapes():
    assert ltr("6H 801", "en") == "6H 801"
    assert ltr("6H 801", "he") == "<bdi>6H 801</bdi>"
    assert ltr("<x>", "he") == "<bdi>&lt;x&gt;</bdi>"


def test_the_language_is_only_he_or_en():
    assert lang_of("he") == "he"
    for bad in (None, "", "HE", "he ", "fr", "en"):
        assert lang_of(bad) == "en", bad


def test_page_url_adds_the_language_only_in_hebrew():
    assert page_url("/offers/abc", "he") == "/offers/abc?lang=he"
    assert page_url("/offers/abc", "en") == "/offers/abc"


def test_t_gives_the_text_of_the_language_with_values():
    assert t("offers.option", "en", n=2) == "Option 2"
    assert t("offers.option", "he", n=2) == "אפשרות 2"
    assert t("refund_line", "en", amount="3,060.00 NIS") == "Refund: 3,060.00 NIS"
