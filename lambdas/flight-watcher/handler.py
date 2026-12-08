"""The flight watcher: reads the Israir feed from data.gov.il and posts its rows to trips-service.

Runs as the Lambda handler (lambda_handler, every 15 minutes) and as a command for the demo:
    python handler.py                    live feed
    python handler.py --from-file FILE   a saved feed answer (a replay, for the demo only)

Standard library only. It keeps no data and decides nothing: trips-service merges the rows (FR1).
The key is never printed or logged. A failure is one line; the Lambda returns normally, so there is no retry.
"""

import argparse
import json
import logging
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

logger = logging.getLogger("flight-watcher")
# Lambda's Python runtime shows only WARNING and above by default. Without this line the INFO line of a successful
# run never reaches CloudWatch. Only this logger changes; the root logger and the libraries stay as they are.
logger.setLevel(logging.INFO)

RESOURCE_ID = "e83f763b-b7d7-479e-b172-ae981ddc6de5"  # the Israir flights resource on data.gov.il
FEED_URL = "https://data.gov.il/api/3/action/datastore_search"
AIRLINE = "6H"
DOMESTIC = "ISRAEL"  # the CHLOCCT value of a domestic flight (Eilat), dropped here
MAX_ROWS = 1000  # trips-service refuses more; the watcher stops instead of cutting
FEED_TIMEOUT_S = 20
TRIPS_TIMEOUT_S = 10
USER_AGENT = "flight-watcher/1.0"  # generic on purpose: no project or account name leaves this code
KEPT_FIELDS = ("CHFLTN", "CHAORD", "CHSTOL", "CHPTOL", "CHRMINE")  # the only fields that are posted


class WatcherError(Exception):
    """One clear reason the run stopped. The text never has a key, a body or a traveler's data."""


def get_config(environ: Any = os.environ) -> tuple[str, str]:
    """The trips-service address and the webhook key, from the environment. Names the variable when one is missing."""
    trips_url = environ.get("TRIPS_URL", "").strip()
    key = environ.get("WEBHOOK_KEY", "").strip()
    if not trips_url:
        raise WatcherError("TRIPS_URL is not set")
    if not key:
        raise WatcherError("WEBHOOK_KEY is not set")
    return trips_url, key


def fetch_feed() -> list[Any]:
    """The records of the Israir flights. Asks for one more than the limit, so an over-long feed shows up."""
    query = urllib.parse.urlencode(
        {"resource_id": RESOURCE_ID, "filters": json.dumps({"CHOPER": AIRLINE}), "limit": MAX_ROWS + 1}
    )
    request = urllib.request.Request(f"{FEED_URL}?{query}", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=FEED_TIMEOUT_S) as response:
            answer = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise WatcherError(f"the feed answered status {exc.code}") from None
    except (urllib.error.URLError, OSError):
        raise WatcherError("the feed could not be reached") from None
    except ValueError:  # the answer is not JSON
        raise WatcherError("the feed answer is not JSON") from None
    # Check each level before reading the next: a wrong shape must be this error, not a crash.
    result = answer.get("result") if isinstance(answer, dict) else None
    records = result.get("records") if isinstance(result, dict) else None
    if not isinstance(answer, dict) or answer.get("success") is not True or not isinstance(records, list):
        raise WatcherError("the feed answer has no records")
    return records


def to_rows(records: list[Any]) -> list[Any]:
    """Drop the domestic rows and keep only the five fields. A record that is not an object is passed on,
    so trips-service counts it as skipped."""
    rows = []
    for record in records:
        if not isinstance(record, dict):
            rows.append(record)
            continue
        if str(record.get("CHLOCCT", "")).strip().upper() == DOMESTIC:
            continue
        rows.append({name: record.get(name) for name in KEPT_FIELDS})
    return rows


def check_size(records: list[Any]) -> None:
    # More than the limit: nothing is sent. Cutting the list would hide flights, so the run stops instead.
    if len(records) > MAX_ROWS:
        raise WatcherError(f"the feed has more than {MAX_ROWS} rows: nothing was sent")


def post_rows(rows: list[Any], trips_url: str, key: str) -> dict[str, int]:
    """Send the rows to trips-service and return its counts. Raises WatcherError with a short reason."""
    body = json.dumps({"rows": rows}).encode()
    request = urllib.request.Request(
        f"{trips_url.rstrip('/')}/webhooks/flight-status",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "X-Webhook-Key": key, "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(request, timeout=TRIPS_TIMEOUT_S) as response:
            answer = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        # The status only: the body could hold text we do not want in a log.
        raise WatcherError(f"trips-service answered status {exc.code}") from None
    except (urllib.error.URLError, OSError):
        raise WatcherError("trips-service is not reachable") from None
    except ValueError:
        raise WatcherError("trips-service gave an answer we do not understand") from None
    if not isinstance(answer, dict) or "accepted" not in answer:
        raise WatcherError("trips-service gave an answer we do not understand")
    return answer


def run(trips_url: str, key: str, records: list[Any] | None = None) -> dict[str, int]:
    """One watcher run: the feed (or the saved records), filtered, then posted. Returns trips-service's counts."""
    if records is None:
        records = fetch_feed()
    check_size(records)
    return post_rows(to_rows(records), trips_url, key)


def lambda_handler(event: Any, context: Any) -> dict[str, Any]:
    """The Lambda entry point. It never raises: a failure is logged as one line and returned as a status."""
    try:
        trips_url, key = get_config()
        counts = run(trips_url, key)
    except WatcherError as exc:
        logger.error("flight-watcher stopped: %s", exc)
        return {"status": "error", "message": str(exc)}
    logger.info("flight-watcher: %s", counts)
    return {"status": "ok", **counts}


def load_saved(path: str) -> list[Any]:
    """The records of a saved feed answer (the same shape the live feed returns)."""
    try:
        with open(path, encoding="utf-8") as file:
            answer = json.load(file)
        records = answer["result"]["records"]
    except (OSError, ValueError, KeyError, TypeError):
        raise WatcherError("the file is not a saved feed answer") from None
    if not isinstance(records, list):
        raise WatcherError("the file is not a saved feed answer")
    return records


def main(argv: list[str] | None = None) -> int:
    """The command line. Prints one line of counts and returns 0, or one line of error and returns 1."""
    parser = argparse.ArgumentParser(description="Post the Israir flight feed to trips-service.")
    parser.add_argument("--from-file", metavar="FILE", help="replay a saved feed answer instead of the live feed")
    args = parser.parse_args(argv)
    try:
        trips_url, key = get_config()
        records = load_saved(args.from_file) if args.from_file else None
        counts = run(trips_url, key, records)
    except WatcherError as exc:
        print(f"flight-watcher stopped: {exc}", file=sys.stderr)
        return 1
    print(" ".join(f"{name}={value}" for name, value in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
