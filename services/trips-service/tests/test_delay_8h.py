"""A delay of 8h or more: a cancellation that keeps its new time and gets a private seat block.

A real cancellation after it is recognised only by an explicit signal: a CNL notice or the feed's CANCELED status.
"""

import json
from datetime import timedelta

import httpx2
import pytest

from app import queue
from app.config import get_settings
from app.main import app
from app.webhooks import get_received_at
from tests.helpers import add_booking_on_flight, new_connection
from tests.test_delays import (  # noqa: F401  (fixtures and helpers of the same world)
    KEY,
    SCHEDULED,
    airline,
    api,
    book,
    empty_queue_url_cache,
    job_count,
    post,
    row,
    sqs,
    state,
    suppliers,
)

BEFORE = SCHEDULED - timedelta(days=3)
LATE = SCHEDULED + timedelta(minutes=540)


def z(value):
    return value.isoformat().replace("+00:00", "Z")


@pytest.fixture
def clock(api):
    now = [BEFORE]
    app.dependency_overrides[get_received_at] = lambda: now[0]
    return now


def tim(api, minutes):
    body = {
        "type": "TIM", "flight_number": "123", "direction": "D", "scheduled_time": z(SCHEDULED),
        "notice_at": z(BEFORE), "new_time": z(SCHEDULED + timedelta(minutes=minutes)),
    }
    return api.post("/webhooks/airline", json=body, headers={"X-Webhook-Key": KEY})


def feed(api, minutes):
    return post(api, [row(minutes)])


def feed_cancel(api):
    return post(api, [row(540, status="CANCELED")])


REPORTS = pytest.mark.parametrize("report", [feed, tim], ids=["feed", "tim"])
CANCELS = pytest.mark.parametrize("cancel", [feed_cancel, airline], ids=["feed", "cnl"])


def bodies(suppliers, path):
    return [json.loads(r.content) for r in suppliers.calls if r.url.path == path]


def private(suppliers):
    return bodies(suppliers, "/seat-blocks/delayed")


def late_cancels(suppliers):
    return [b for b in bodies(suppliers, "/seat-blocks/cancel") if b["scheduled_time"] == z(LATE)]


@REPORTS
def test_the_new_time_is_kept_and_the_block_has_the_seats_of_all_passengers(api, db, sqs, suppliers, clock, report):
    add_booking_on_flight(db, flight_id=book(db))

    report(api, 540)

    assert state(db)[0] == [("CANCELLED", LATE)]
    assert private(suppliers) == [
        {"flight_number": "123", "direction": "D", "airport_code": "TLV", "scheduled_time": z(LATE), "seats": 4}
    ]
    assert job_count(sqs) == 1


@REPORTS
def test_the_job_carries_the_new_time(api, db, sqs, clock, report):
    book(db)

    report(api, 540)

    url = queue.queue_url(sqs, get_settings())
    job = json.loads(sqs.receive_message(QueueUrl=url)["Messages"][0]["Body"])
    assert (job["type"], job["new_time"]) == ("CANCELLED", z(LATE))


@REPORTS
def test_a_report_learned_after_the_new_time_keeps_no_time(api, db, suppliers, clock, report):
    book(db)
    clock[0] = LATE

    report(api, 540)

    assert state(db)[0] == [("CANCELLED", None)]
    assert private(suppliers) == []


@REPORTS
def test_the_same_report_after_the_new_time_changes_nothing(api, db, sqs, suppliers, clock, report):
    book(db)
    report(api, 540)
    before = state(db)
    clock[0] = LATE + timedelta(minutes=1)

    report(api, 540)

    assert state(db) == before  # no notice, the disruption and the legs unchanged
    assert len(private(suppliers)) == 1  # no second call about the block
    assert late_cancels(suppliers) == []


@REPORTS
def test_a_delay_of_6h_that_grows_to_9h_gets_no_private_block(api, db, suppliers, clock, report):
    book(db)
    report(api, 360)

    report(api, 540)

    assert [kind for kind, _ in state(db)[0]] == ["DELAY_5H"]
    assert private(suppliers) == []


def test_a_drifting_feed_uses_the_stored_time(api, db, suppliers, clock):
    book(db)
    feed(api, 540)

    feed(api, 570)

    assert state(db)[0] == [("CANCELLED", LATE)]
    assert [b["scheduled_time"] for b in private(suppliers)] == [z(LATE), z(LATE)]


@REPORTS
def test_a_delay_of_2h_that_grows_to_9h_gets_the_block(api, db, sqs, suppliers, clock, report):
    book(db)
    report(api, 150)

    report(api, 540)

    assert state(db)[0] == [("CANCELLED", LATE)]
    assert len(private(suppliers)) == 1
    assert job_count(sqs) == 1


@CANCELS
def test_a_real_cancellation_adds_one_notice_and_cancels_the_block_every_time(api, db, suppliers, clock, cancel):
    book(db)
    feed(api, 540)

    cancel(api)
    cancel(api)

    notices = state(db)[2]
    assert len(notices) == 1 and "is cancelled" in notices[0]
    assert state(db)[0] == [("CANCELLED", LATE)]
    assert len(late_cancels(suppliers)) == 2
    assert len(private(suppliers)) == 1


@CANCELS
def test_a_real_cancellation_reaches_a_traveler_who_took_the_delayed_flight(api, db, suppliers, clock, cancel):
    book(db)
    feed(api, 540)
    late_id = db.execute(
        "INSERT INTO flight (flight_number, direction, airport_code, scheduled_time) VALUES ('123','D','TLV',%s) "
        "RETURNING id",
        (LATE,),
    ).fetchone()[0]
    db.execute("UPDATE segment SET flight_id = %s, status = 'confirmed'", (late_id,))
    db.execute("UPDATE case_ SET status = 'DONE'")
    db.commit()

    cancel(api)

    assert len(state(db)[2]) == 1
    assert state(db)[3] == ["cancelled"]
    assert len(late_cancels(suppliers)) == 1


def test_a_failed_cancel_of_the_block_is_retried_by_the_next_report(api, db, suppliers, clock):
    book(db)
    tim(api, 540)
    working = suppliers.handle
    answers = iter([httpx2.Response(500)])

    def fail_once(request):
        reply = working(request)
        return next(answers, reply)

    suppliers.client._transport = httpx2.MockTransport(fail_once)

    assert airline(api).status_code == 502
    assert airline(api).status_code == 200

    assert len(state(db)[2]) == 1
    assert len(late_cancels(suppliers)) == 2


def test_if_the_block_cannot_be_made_no_job_is_sent_and_a_repeat_completes(api, db, sqs, suppliers, clock):
    book(db)
    working = suppliers.handle
    suppliers.client._transport = httpx2.MockTransport(
        lambda r: httpx2.Response(500) if r.url.path == "/seat-blocks/delayed" else working(r)
    )

    assert tim(api, 540).status_code == 502
    assert job_count(sqs) == 0
    suppliers.client._transport = httpx2.MockTransport(working)
    tim(api, 540)

    assert job_count(sqs) == 1


@CANCELS
def test_a_plain_cancellation_is_as_before(api, db, suppliers, clock, cancel):
    book(db)

    cancel(api)
    cancel(api)

    assert state(db)[0] == [("CANCELLED", None)]
    assert state(db)[2] == []
    assert private(suppliers) == [] and late_cancels(suppliers) == []
