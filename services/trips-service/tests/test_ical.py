"""PR 19, slice 2b: app/ical.py, the calendar file builder. Pure: no database, no clock."""

import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from app.ical import build_ics, escape_text, fold_line, uid_of

UTC = timezone.utc
START = datetime(2026, 12, 8, 13, 30, tzinfo=UTC)
STAMP = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)


def unfold(text: str) -> list[str]:
    """The logical lines of a calendar file: a line that starts with a space continues the one before it."""
    lines: list[str] = []
    for line in text.split("\r\n")[:-1]:
        if line.startswith(" "):
            lines[-1] += line[1:]
        else:
            lines.append(line)
    return lines


def test_escape_text_escapes_backslash_comma_semicolon_and_newline():
    assert escape_text("a\\b,c;d\ne") == r"a\\b\,c\;d\ne"
    assert escape_text("a\r\nb") == "a\\nb"


def test_a_short_line_is_not_folded():
    assert fold_line("SUMMARY:short") == "SUMMARY:short"


def test_a_long_line_is_folded_at_75_bytes_and_unfolds_to_the_original():
    line = "SUMMARY:" + "x" * 200
    folded = fold_line(line)
    parts = folded.split("\r\n")
    assert len(parts) > 1 and all(len(p.encode()) <= 75 for p in parts)
    assert all(p.startswith(" ") for p in parts[1:])
    assert "".join([parts[0]] + [p[1:] for p in parts[1:]]) == line


def test_folding_never_splits_a_multibyte_character():
    line = "SUMMARY:" + "ש" * 80  # 2 bytes each
    folded = fold_line(line)
    parts = folded.split("\r\n")
    assert all(len(p.encode()) <= 75 for p in parts)
    assert "".join([parts[0]] + [p[1:] for p in parts[1:]]) == line  # every part is valid text


def test_the_uid_is_a_hash_of_the_case_id_with_a_fixed_suffix():
    expected = hashlib.sha256(b"issta-trip-rescue-case-7").hexdigest()[:32] + "@trips.invalid"
    assert uid_of(7) == expected
    assert uid_of(7) != uid_of(8)


def test_the_file_has_exactly_the_planned_lines_and_crlf():
    text = build_ics(case_id=7, summary="Flight 6H900 to ATH (departs)", start=START, stamp=STAMP)
    assert text.endswith("\r\n") and "\n" not in text.replace("\r\n", "")
    assert text.split("\r\n")[:-1] == [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Issta Trip Rescue//Trips//EN",
        "BEGIN:VEVENT",
        f"UID:{uid_of(7)}",
        "DTSTAMP:20261205T090000Z",
        "DTSTART:20261208T133000Z",
        "SUMMARY:Flight 6H900 to ATH (departs)",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    assert "DTEND" not in text


def test_dtstart_is_converted_to_utc():
    israel = timezone(timedelta(hours=2))
    text = build_ics(case_id=1, summary="x", start=datetime(2026, 12, 8, 15, 30, tzinfo=israel), stamp=STAMP)
    assert "DTSTART:20261208T133000Z" in text


def test_a_naive_time_is_refused():
    with pytest.raises(ValueError):
        build_ics(case_id=1, summary="x", start=datetime(2026, 12, 8, 13, 30), stamp=STAMP)


def test_the_summary_is_escaped_and_every_line_is_short():
    text = build_ics(case_id=1, summary="a,b;c" + "y" * 100, start=START, stamp=STAMP)
    assert all(len(line.encode()) <= 75 for line in text.split("\r\n"))
    assert [line for line in unfold(text) if line.startswith("SUMMARY")] == ["SUMMARY:a" + chr(92) + ",b" + chr(92) + ";c" + "y" * 100]
