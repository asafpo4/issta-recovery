"""The calendar file (iCalendar, RFC 5545) of a chosen flight. Pure: no database, no clock, no settings.

The file holds one event with a start time and a short summary. It has no name, no email, no booking id and no
token: the UID is a hash of the case id, so the file says nothing about who the traveler is.
"""

import hashlib
from datetime import datetime, timezone

CRLF = "\r\n"
MAX_LINE_BYTES = 75  # RFC 5545: a longer line is folded
PRODID = "-//Issta Trip Rescue//Trips//EN"


def escape_text(value: str) -> str:
    """Escape a TEXT value: the backslash first (so the others are not escaped twice), then , ; and line breaks."""
    value = value.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;")
    return value.replace("\r\n", "\\n").replace("\n", "\\n")


def fold_line(line: str) -> str:
    """Fold a line so that no part is longer than 75 bytes. A continuation starts with one space (counted in the 75).

    The cut is made on characters, never inside a multi-byte one, so every part is valid UTF-8."""
    parts: list[str] = []
    current, size = "", 0
    for char in line:
        width = len(char.encode("utf-8"))
        limit = MAX_LINE_BYTES - (1 if parts else 0)  # the leading space of a continuation line
        if size + width > limit:
            parts.append(current)
            current, size = "", 0
        current += char
        size += width
    parts.append(current)
    return (CRLF + " ").join(parts)


def uid_of(case_id: int) -> str:
    """A stable id for the event: the same case always gives the same UID, so a second import updates the event."""
    digest = hashlib.sha256(f"issta-trip-rescue-case-{case_id}".encode()).hexdigest()[:32]
    return f"{digest}@trips.invalid"  # .invalid: a name that can never be a real address


def _utc_stamp(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ValueError("a calendar time must have a time zone")
    return moment.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def build_ics(case_id: int, summary: str, start: datetime, stamp: datetime) -> str:
    """The file text: CRLF after every line, folded at 75 bytes. DTSTART only (no DTEND is valid)."""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{PRODID}",
        "BEGIN:VEVENT",
        f"UID:{uid_of(case_id)}",
        f"DTSTAMP:{_utc_stamp(stamp)}",
        f"DTSTART:{_utc_stamp(start)}",
        f"SUMMARY:{escape_text(summary)}",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return "".join(fold_line(line) + CRLF for line in lines)
