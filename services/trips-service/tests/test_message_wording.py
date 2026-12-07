"""PR 9.6 wording: a message shows only the sections that apply to this passenger's delay.

A delay of 2h to under 5h has section 7(a) only. An early departure of more than 5h has 8(a), and 8(b) with
the compensation sentence only when it is brought forward by MORE than 8 hours. Pure text: no database, no network.
"""

from datetime import datetime, timedelta, timezone

from app.messages import delay_2h_text, early_text

SCHEDULED = datetime(2026, 12, 8, 13, 30, tzinfo=timezone.utc)
CONTACT_NO_COMPENSATION = "Please contact an Issta representative for a refund or a replacement flight."
CONTACT_WITH_COMPENSATION = "Please contact an Issta representative for a refund, a replacement flight or compensation."
SECTION_8B = "Under section 8(b), if it is brought forward by more than 8 hours, compensation may also be owed."


def early(hours: float) -> str:
    """The text of a departure brought forward by `hours`."""
    new_time = SCHEDULED - timedelta(hours=hours)
    return early_text("123", "D", "TLV", new_time, SCHEDULED)


def test_a_delay_of_2h_has_section_7a_only():
    text = delay_2h_text("123", "D", "TLV", SCHEDULED + timedelta(hours=3))

    assert "Under section 7(a)" in text
    assert "7(b)" not in text
    assert "replacement flight" not in text


def test_an_early_departure_of_6h_has_no_8b_and_no_compensation_in_the_contact_line():
    text = early(6)

    assert "Under section 8(a)" in text
    assert "8(b)" not in text
    assert "compensation" not in text
    assert text.endswith(CONTACT_NO_COMPENSATION)


def test_exactly_8h_early_has_no_8b_because_it_is_not_more_than_8h():
    text = early(8)

    assert "8(b)" not in text
    assert "compensation" not in text
    assert text.endswith(CONTACT_NO_COMPENSATION)


def test_9h_early_has_8b_and_compensation_in_the_contact_line():
    text = early(9)

    assert SECTION_8B in text
    assert text.endswith(CONTACT_WITH_COMPENSATION)


def test_8h_and_1_minute_early_has_8b():
    new_time = SCHEDULED - timedelta(hours=8, minutes=1)
    text = early_text("123", "D", "TLV", new_time, SCHEDULED)

    assert SECTION_8B in text
    assert text.endswith(CONTACT_WITH_COMPENSATION)
