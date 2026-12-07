"""The demo label of a stay must not change when the check-in moves (the choice can move it)."""

from datetime import date, timedelta

from app.demo import _stay_text
from app.hotel import LONG_PAST

CHECK_IN = date(2026, 12, 20)
CHECK_OUT = date(2026, 12, 25)


def test_free_stay_keeps_free_label_after_check_in_moves_later():
    # Free stays store the original check-in as the deadline. Moving the check-in one day later must not change this.
    text = _stay_text(CHECK_IN + timedelta(days=1), CHECK_OUT, 600, CHECK_IN, False)
    assert "free cancellation" in text
    assert "non-refundable" not in text


def test_free_stay_keeps_free_label_after_check_in_moves_earlier():
    text = _stay_text(CHECK_IN - timedelta(days=1), CHECK_OUT, 600, CHECK_IN, False)
    assert "free cancellation" in text


def test_free_stay_label_when_not_moved():
    assert "free cancellation" in _stay_text(CHECK_IN, CHECK_OUT, 600, CHECK_IN, False)


def test_non_refundable_stay_stays_non_refundable_after_check_in_moves():
    # Non-refundable stays store a deadline about a year before check-in.
    deadline = CHECK_IN - LONG_PAST
    assert "non-refundable" in _stay_text(CHECK_IN, CHECK_OUT, 600, deadline, False)
    assert "non-refundable" in _stay_text(CHECK_IN + timedelta(days=1), CHECK_OUT, 600, deadline, False)
    assert "non-refundable" in _stay_text(CHECK_IN - timedelta(days=1), CHECK_OUT, 600, deadline, False)
