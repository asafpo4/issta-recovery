"""The cap in the whole job graph: what is offered, held and posted. Same fakes as test_handler.py."""

import json

import pytest

from app.jobs import JobParseError, parse_job
from helpers import job_body, make_job
from test_handler import FakeSuppliers, FakeTrips, build, case, job, real_blocks

# Flight 565 leaves 03-12 18:20 Israel time; the replacements are 563 and 569 (03-12) and 561 and 565 (04-12).


def hotel(check_in, check_out, nightly="600.00"):
    return {"check_in": check_in, "check_out": check_out, "nightly_price": nightly, "free_cancel_until": "2025-12-03"}


def run(settings, *cases):
    suppliers, trips = FakeSuppliers(real_blocks()), FakeTrips()
    build(settings, suppliers, trips)(job(list(cases)))
    return suppliers, trips


def flights(trips, case_id):
    return [o.get("flight_number", o["kind"]) for o in trips.body(case_id)["offers"]]


def test_a_flight_that_leaves_no_hotel_night_is_not_offered(settings):
    # Check-out 04-12: arriving on the 4th (561, 565) leaves no night.
    with_hotel = {**case(1, 2), "hotel": hotel("2026-12-03", "2026-12-04")}

    suppliers, trips = run(settings, with_hotel)

    assert flights(trips, 1) == ["569", "563", "REFUND"]
    assert {c["flight_number"] for c in suppliers.hold_calls} == {"569", "563"}


def test_when_every_flight_is_over_the_cap_only_the_refund_is_offered(settings):
    # A premium hotel from the 6th: every replacement means 2 or 3 extra nights.
    with_hotel = {**case(1, 2), "hotel": hotel("2026-12-06", "2026-12-09", "2200.00")}

    suppliers, trips = run(settings, with_hotel)

    assert flights(trips, 1) == ["REFUND"]
    assert trips.body(1)["offers"][0]["refund_amount"] == "1840.00"  # never capped
    assert suppliers.hold_calls == []


@pytest.mark.parametrize("extra", [{}, {"hotel": None}])
def test_a_flight_only_booking_is_offered_as_before(settings, extra):
    _, trips = run(settings, {**case(1, 2), **extra})

    assert flights(trips, 1) == ["569", "563", "REFUND"]


def test_the_cap_is_per_case(settings):
    expensive = {**case(1, 2), "hotel": hotel("2026-12-06", "2026-12-09", "2200.00")}

    _, trips = run(settings, expensive, case(2, 2))

    assert flights(trips, 1) == ["REFUND"]
    assert flights(trips, 2) == ["569", "563", "REFUND"]


@pytest.mark.parametrize(
    "bad",
    [
        hotel("2026-12-03", "2026-12-03"),
        {**hotel("2026-12-03", "2026-12-08"), "nightly_price": 600},  # money must be text
        {**hotel("2026-12-03", "2026-12-08"), "extra": 1},
    ],
)
def test_a_bad_hotel_is_refused(bad):
    body = make_job()
    body["cases"][0]["hotel"] = bad

    with pytest.raises(JobParseError):
        parse_job(json.dumps(body))


def test_a_job_with_no_hotel_field_still_parses():
    assert parse_job(job_body()).cases[0].hotel is None
