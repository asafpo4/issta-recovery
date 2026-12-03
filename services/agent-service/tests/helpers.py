"""Small helpers for the tests: a valid job and its JSON body."""

import copy
import json

VALID_JOB = {
    "version": 1,
    "type": "CANCELLED",
    "disruption_id": 3,
    "flight": {
        "flight_number": "565",
        "direction": "D",
        "airport_code": "XXX",
        "scheduled_time": "2026-12-04T13:25:00Z",
    },
    "notice_at": "2026-12-02T12:02:50Z",
    "cases": [
        {
            "case_id": 7,
            "status": "OPEN",
            "booking_id": 85,
            "passenger_count": 2,
            "package_price": "500.00",
            "leg": "outbound",
        },
        {
            "case_id": 8,
            "status": "CONTACT",
            "booking_id": 90,
            "passenger_count": 1,
            "package_price": "300.00",
            "leg": "return",
        },
    ],
}


def make_job(**changes):
    # A deep copy of the valid job, with top-level fields replaced.
    job = copy.deepcopy(VALID_JOB)
    job.update(changes)
    return job


def job_body(**changes) -> str:
    return json.dumps(make_job(**changes))


# Seat blocks and flights for the candidate tests
from datetime import datetime, timedelta, timezone  # noqa: E402

from app.jobs import Flight  # noqa: E402
from app.suppliers import SeatBlock  # noqa: E402

CANCELLED_TIME = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


def cancelled_flight(when=CANCELLED_TIME, number="6H100", direction="D", airport="ATH"):
    return Flight(flight_number=number, direction=direction, airport_code=airport, scheduled_time=when)


def seat_block(when=CANCELLED_TIME + timedelta(hours=6), number="6H200", direction="D", airport="ATH",
               total=20, sold=5, held=0, free=15, cancelled=False):
    return SeatBlock(flight_number=number, direction=direction, airport_code=airport, scheduled_time=when,
                     total=total, sold=sold, held=held, free=free, cancelled=cancelled)


def block_json(**changes) -> dict:
    # What suppliers-sim answers for one block (SeatBlockOut).
    data = {"flight_number": "6H200", "direction": "D", "airport_code": "ATH",
            "scheduled_time": "2026-12-08T18:00:00Z", "total": 20, "sold": 5, "held": 0, "free": 15, "cancelled": False}
    return {**data, **changes}


def hold_json(**changes) -> dict:
    # What suppliers-sim answers for one hold (HoldOut).
    data = {"id": 7, "case_id": "42", "flight_number": "6H200", "direction": "D",
            "scheduled_time": "2026-12-08T18:00:00Z", "passengers": 2, "status": "HELD",
            "created_at": "2026-12-08T00:00:00Z", "expires_at": "2026-12-08T15:00:00Z"}
    return {**data, **changes}
