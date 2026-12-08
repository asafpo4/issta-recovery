"""Writes a one-row saved feed answer that cancels one flight, for the demo (infra/README.md, block 21).

    python3 make_replay.py NUMBER DIRECTION "YYYY-MM-DD HH:MM" FILE
    python3 handler.py --from-file FILE

The date and time are the ones the demo page shows: Israel time. The feed also gives Israel time, with no zone,
so nothing is converted here; only the shape of the text changes. Standard library only. Not part of the Lambda.
"""

import json
import re
import sys
from datetime import datetime

USAGE = 'make_replay.py NUMBER DIRECTION "YYYY-MM-DD HH:MM" FILE'
NUMBER_SHAPE = re.compile(r"(?:6H ?)?([0-9]{1,4})", re.IGNORECASE)
TIME_SHAPE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}")


def build_answer(flight_number: str, direction: str, scheduled: str) -> dict:
    """The saved answer, in the shape of data.gov.il. Raises ValueError with a short reason for a wrong value."""
    number = NUMBER_SHAPE.fullmatch(flight_number)
    if number is None:
        raise ValueError("NUMBER must be a flight number of 1 to 4 digits")
    if direction not in ("D", "A"):
        raise ValueError("DIRECTION must be D or A")
    wrong_time = 'the date and time must be "YYYY-MM-DD HH:MM", as on the demo page'
    if not TIME_SHAPE.fullmatch(scheduled):
        raise ValueError(wrong_time)
    try:
        when = datetime.strptime(scheduled, "%Y-%m-%d %H:%M").isoformat()  # a date such as 30 February fails here
    except ValueError:
        raise ValueError(wrong_time) from None
    row = {
        "CHFLTN": f"6H {number[1]}",
        "CHAORD": direction,
        "CHSTOL": when,
        "CHPTOL": when,  # the same time: a cancellation, not a delay
        "CHRMINE": "CANCELED",  # the feed's own spelling, with one L
    }
    return {"success": True, "result": {"records": [row]}}


def main(argv: list[str] | None = None) -> int:
    """Writes the file and prints one line (0), or prints one line of error and writes nothing (1)."""
    argv = sys.argv[1:] if argv is None else argv
    # Read by hand: argparse would answer a mistake with two lines.
    if len(argv) != 4:
        print(f"make_replay: expected 4 arguments: {USAGE}", file=sys.stderr)
        return 1
    number, direction, scheduled, path = argv
    try:
        answer = build_answer(number, direction, scheduled)
        with open(path, "w", encoding="utf-8") as file:
            json.dump(answer, file)
    except ValueError as exc:
        print(f"make_replay: {exc}; no file was written", file=sys.stderr)
        return 1
    except OSError:
        print("make_replay: the file cannot be written", file=sys.stderr)
        return 1
    print(f"wrote {path}: flight {number} {direction} {scheduled} CANCELED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
