import json
import logging
import threading
import time

import pytest
from botocore.exceptions import EndpointConnectionError

from app import queue
from app.consumer import Consumer, poll_once
from app.jobs import Job
from helpers import job_body, make_job


def send(sqs, settings, body):
    sqs.send_message(QueueUrl=queue.queue_url(sqs, settings), MessageBody=body)


def prepare_queue(sqs, settings):
    """Create the queue in THIS thread before a consumer thread starts.

    moto's create_queue has no lock: it looks for the queue, and only then stores a new one. If the consumer's
    first poll and this test's first send both create the queue at the same moment, each can build one, and
    the later store replaces the other. A message sent to the replaced queue is lost, and the test then waits
    for it until its limit. With the queue made first, only one thread ever creates it.
    """
    queue.queue_url(sqs, settings)


def counts(sqs, settings):
    url = queue.queue_url(sqs, settings)
    attrs = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["All"])["Attributes"]
    return int(attrs["ApproximateNumberOfMessages"]), int(attrs["ApproximateNumberOfMessagesNotVisible"])


def poll(sqs, settings, handler):
    # wait 0 and visibility 0: the test never sleeps, and a kept message is at once receivable again.
    return poll_once(sqs, settings, handler, wait_seconds=0, visibility_timeout=0)


# For the slowest test: the limit only matters when something is wrong, so it can be generous.
LONG_LIMIT = 20.0


def wait_until(condition, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


def test_message_is_deleted_after_a_successful_handler(sqs, settings):
    send(sqs, settings, job_body())
    seen = []

    poll(sqs, settings, seen.append)

    assert [job.disruption_id for job in seen] == [3]
    assert isinstance(seen[0], Job)
    assert counts(sqs, settings) == (0, 0)


def test_message_is_not_deleted_when_the_handler_raises(sqs, settings):
    send(sqs, settings, job_body())

    def broken(job):
        raise RuntimeError("boom")

    poll(sqs, settings, broken)

    # Still on the queue: receivable again, and this is its second receive.
    again = queue.receive_jobs(sqs, settings, wait_seconds=0, visibility_timeout=60)
    assert len(again) == 1
    assert again[0].receive_count == 2


@pytest.mark.parametrize(
    "body",
    [
        "not json",
        json.dumps(make_job(version=2)),
        json.dumps(make_job(surprise="x")),
        "[]",
    ],
    ids=["not-json", "unknown-version", "extra-field", "json-list"],
)
def test_invalid_message_is_not_deleted_and_the_handler_is_not_called(sqs, settings, body):
    send(sqs, settings, body)
    seen = []

    poll(sqs, settings, seen.append)

    assert seen == []
    again = queue.receive_jobs(sqs, settings, wait_seconds=0, visibility_timeout=60)
    assert len(again) == 1
    assert again[0].body == body


def test_same_job_twice_reaches_handler_twice_idempotency_comes_later(sqs, settings):
    send(sqs, settings, job_body())
    send(sqs, settings, job_body())
    seen = []

    poll(sqs, settings, seen.append)
    poll(sqs, settings, seen.append)

    assert [job.disruption_id for job in seen] == [3, 3]


def test_poll_on_an_empty_queue_does_nothing(sqs, settings):
    seen = []

    assert poll(sqs, settings, seen.append) == 0
    assert seen == []


def handle_job(job):
    # A stand-in for the real handler: it logs ids and counts only, like the real one must.
    logging.getLogger("app.test").info("job received: disruption %s, %s cases", job.disruption_id, len(job.cases))


def test_logs_have_ids_and_counts_only(sqs, settings, caplog):
    caplog.set_level(logging.INFO)
    url = queue.queue_url(sqs, settings)
    send(sqs, settings, job_body())
    bad = make_job()
    bad["cases"][0]["package_price"] = "SECRET-VALUE"
    send(sqs, settings, json.dumps(bad))

    poll(sqs, settings, handle_job)
    poll(sqs, settings, handle_job)

    text = caplog.text
    assert "disruption 3" in text
    assert "2 cases" in text
    assert "package_price" in text  # the field path of the invalid message
    assert url not in text
    assert "asaf-issta-jobs" not in text
    assert "SECRET-VALUE" not in text
    assert "565" not in text  # the flight number is not logged either


def test_handler_error_log_has_the_class_name_not_the_text(sqs, settings, caplog):
    caplog.set_level(logging.INFO)
    send(sqs, settings, job_body())

    def broken(job):
        raise RuntimeError("secret detail")

    poll(sqs, settings, broken)

    assert "RuntimeError" in caplog.text
    assert "secret detail" not in caplog.text


# The thread
def make_consumer(sqs, settings, handler):
    prepare_queue(sqs, settings)
    return Consumer(sqs, settings, handler, wait_seconds=0, visibility_timeout=60, retry_delay=0.01)


def test_consumer_state_is_not_started_before_start(sqs, settings):
    assert make_consumer(sqs, settings, lambda job: None).state == "not_started"


def test_consumer_thread_handles_a_message_and_stops_fast(sqs, settings):
    got = threading.Event()
    consumer = make_consumer(sqs, settings, lambda job: got.set())
    consumer.start()
    try:
        send(sqs, settings, job_body())
        assert got.wait(5)
        assert wait_until(lambda: counts(sqs, settings) == (0, 0))
        # The state changes after poll_once returns, so it can still be "starting" for a moment.
        assert wait_until(lambda: consumer.state == "running")
    finally:
        started = time.monotonic()
        consumer.stop()

    assert time.monotonic() - started < 2
    assert consumer.state == "stopped"
    assert not consumer.is_alive()


def test_consumer_survives_a_queue_error_logs_once_and_recovers(sqs, settings, caplog):
    caplog.set_level(logging.INFO)

    class FlakyClient:
        # Fails on the first 5 calls, then works like the real client.
        def __init__(self, real):
            self.real, self.failures = real, 5

        def __getattr__(self, name):
            if self.failures > 0:
                self.failures -= 1
                raise EndpointConnectionError(endpoint_url="http://127.0.0.1:5000")
            return getattr(self.real, name)

    got = threading.Event()
    client = FlakyClient(sqs)
    sqs.create_queue(QueueName="asaf-issta-jobs")
    sqs.send_message(QueueUrl=sqs.get_queue_url(QueueName="asaf-issta-jobs")["QueueUrl"], MessageBody=job_body())
    consumer = Consumer(client, settings, lambda job: got.set(), wait_seconds=0, visibility_timeout=60, retry_delay=0.01)
    consumer.start()
    try:
        assert got.wait(5)
        assert wait_until(lambda: consumer.state == "running")
    finally:
        consumer.stop()

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1  # one line for the whole outage, not one per retry
    assert "EndpointConnectionError" in errors[0].getMessage()
    assert "127.0.0.1" not in caplog.text
    assert any("connected" in r.getMessage() for r in caplog.records)


def test_consumer_recovers_after_the_queue_is_deleted_and_recreated(sqs, settings):
    seen = []
    # Why not make_consumer: its wait_seconds=0 makes the thread poll in a tight loop with no pause. Every moto
    # call is slow Python code, so that thread competes with this one and the delete-and-recreate step took
    # from 0.4 to 2.3 s (and sometimes more than the 5 s limit under load). A 1 s long poll lets it sleep.
    prepare_queue(sqs, settings)  # see prepare_queue: the first create must not race with the consumer's
    consumer = Consumer(sqs, settings, lambda job: seen.append(job.disruption_id), wait_seconds=1, visibility_timeout=60, retry_delay=0.01)
    consumer.start()
    try:
        send(sqs, settings, job_body(disruption_id=1))
        assert wait_until(lambda: seen == [1], LONG_LIMIT)

        # Like a moto restart: the queue is gone. The test does NOT create it again:
        # only the consumer can, after it clears the cached queue URL.
        sqs.delete_queue(QueueUrl=sqs.get_queue_url(QueueName="asaf-issta-jobs")["QueueUrl"])

        def queue_is_back():
            try:
                sqs.get_queue_url(QueueName="asaf-issta-jobs")
                return True
            except Exception:
                return False

        assert wait_until(queue_is_back, LONG_LIMIT)
        send_url = sqs.get_queue_url(QueueName="asaf-issta-jobs")["QueueUrl"]
        sqs.send_message(QueueUrl=send_url, MessageBody=job_body(disruption_id=2))
        assert wait_until(lambda: seen == [1, 2], LONG_LIMIT)
    finally:
        consumer.stop()


def test_a_failing_handler_does_not_kill_the_thread(sqs, settings):
    seen = []

    def handler(job):
        seen.append(job.disruption_id)
        if job.disruption_id == 1:
            raise RuntimeError("boom")

    prepare_queue(sqs, settings)
    consumer = Consumer(sqs, settings, handler, wait_seconds=0, visibility_timeout=60, retry_delay=0.01)
    consumer.start()
    try:
        send(sqs, settings, job_body(disruption_id=1))
        send(sqs, settings, job_body(disruption_id=2))
        assert wait_until(lambda: 2 in seen)
        assert consumer.is_alive()
    finally:
        consumer.stop()


# ---------------------------------------------------------------- the visibility timeout (PR 7.7)
def test_the_default_visibility_timeout_is_150_seconds():
    # A job with the model path (allocation + explanations) can take about 87 s: the message must stay hidden longer.
    import inspect

    from app.consumer import VISIBILITY_TIMEOUT_SECONDS, Consumer

    assert VISIBILITY_TIMEOUT_SECONDS == 150
    assert inspect.signature(Consumer.__init__).parameters["visibility_timeout"].default == 150
