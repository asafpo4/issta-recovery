import json
from decimal import Decimal

import pytest

from app.jobs import JobParseError, parse_job
from helpers import job_body, make_job


def test_valid_job_is_parsed():
    job = parse_job(job_body())

    assert job.version == 1
    assert job.disruption_id == 3
    assert job.flight.flight_number == "565"
    assert job.flight.scheduled_time.utcoffset().total_seconds() == 0
    assert [c.case_id for c in job.cases] == [7, 8]
    assert job.cases[0].package_price == Decimal("500.00")
    assert job.cases[1].status == "CONTACT"


def test_unknown_version_is_refused():
    with pytest.raises(JobParseError):
        parse_job(job_body(version=2))


def test_unknown_type_is_refused():
    with pytest.raises(JobParseError):
        parse_job(job_body(type="DELAYED"))


def test_extra_top_level_field_is_refused():
    with pytest.raises(JobParseError):
        parse_job(job_body(surprise="x"))


def test_extra_field_in_a_case_is_refused():
    job = make_job()
    job["cases"][0]["email"] = "someone@example.com"

    with pytest.raises(JobParseError):
        parse_job(json.dumps(job))


@pytest.mark.parametrize("bad_time", ["2026-12-04T15:25:00+02:00", "2026-12-04T13:25:00"])
def test_time_that_is_not_utc_is_refused(bad_time):
    job = make_job()
    job["flight"]["scheduled_time"] = bad_time

    with pytest.raises(JobParseError):
        parse_job(json.dumps(job))


def test_notice_at_that_is_not_utc_is_refused():
    with pytest.raises(JobParseError):
        parse_job(job_body(notice_at="2026-12-02T14:02:50+02:00"))


@pytest.mark.parametrize("bad_price", ["-1.00", "NaN", "abc", "", "Infinity", 500.0, 500, None])
def test_bad_package_price_is_refused(bad_price):
    job = make_job()
    job["cases"][0]["package_price"] = bad_price

    with pytest.raises(JobParseError):
        parse_job(json.dumps(job))


@pytest.mark.parametrize("field,value", [("status", "DONE"), ("leg", "middle"), ("passenger_count", 0)])
def test_bad_case_value_is_refused(field, value):
    job = make_job()
    job["cases"][0][field] = value

    with pytest.raises(JobParseError):
        parse_job(json.dumps(job))


@pytest.mark.parametrize("body", ["not json at all", "[]", "[1, 2]", '"text"', "null", ""])
def test_body_that_is_not_a_job_object_is_refused(body):
    with pytest.raises(JobParseError):
        parse_job(body)


def test_error_text_never_contains_the_input_values():
    job = make_job()
    job["cases"][0]["package_price"] = "SECRET-VALUE"

    with pytest.raises(JobParseError) as exc:
        parse_job(json.dumps(job))

    assert "SECRET-VALUE" not in str(exc.value)
    assert "package_price" in str(exc.value)
