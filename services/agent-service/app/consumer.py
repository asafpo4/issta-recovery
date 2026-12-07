"""The queue consumer: reads one job at a time and calls a handler.

It runs as a thread inside the agent-service process (started in main.py's lifespan).
A message is deleted ONLY after the handler has returned. A message that is not valid, or whose
handler raises, stays on the queue and comes back after the visibility timeout. After 3 receives
the queue moves it to the dead-letter queue (queue.py sets that up locally).

The log has ids, counts and error class names. Never names, emails, the queue URL, the message
body, a flight number, or the text of an exception (a boto exception can carry the queue URL).
"""

import logging
import threading
from collections.abc import Callable

from botocore.client import BaseClient

from app import queue
from app.config import Settings
from app.jobs import Job, JobParseError, parse_job

logger = logging.getLogger(__name__)

WAIT_SECONDS = 5  # the long poll. stop() waits at most this long, so keep it short
# How long a received message is hidden from other receivers. If the handler takes longer,
# the message comes back and is handled twice (the idempotency key covers that, built later).
# 150 s since the allocation retry (step 17): it adds one model call. The dead-letter queue (PR 10.4) moves a job after 3 receives.
VISIBILITY_TIMEOUT_SECONDS = 150  # a job with the model path (allocation, its retry, explanations): about 118 s
RETRY_DELAY_SECONDS = 10  # the pause after a queue error

Handler = Callable[[Job], None]


def process_message(
    client: BaseClient, settings: Settings, message: queue.QueueMessage, handler: Handler
) -> bool:
    """Handle one message. Returns True if it was handled and deleted. False: it stays on the queue."""
    try:
        job = parse_job(message.body)
    except JobParseError as exc:
        logger.warning("invalid job, kept on the queue (receive %s): %s", message.receive_count, exc)
        return False

    try:
        handler(job)
    except Exception as exc:  # any handler failure keeps the message; only the class name is logged
        logger.error(
            "handler failed for disruption %s, kept on the queue (receive %s): %s",
            job.disruption_id,
            message.receive_count,
            type(exc).__name__,
        )
        return False

    # Not caught here: a delete error goes to the loop, which clears the queue URL and retries.
    queue.delete_job(client, settings, message)
    return True


def poll_once(
    client: BaseClient, settings: Settings, handler: Handler, wait_seconds: int, visibility_timeout: int
) -> int:
    """One receive call. Returns how many messages it got. Queue errors are not caught here."""
    messages = queue.receive_jobs(client, settings, wait_seconds, visibility_timeout)
    for message in messages:
        process_message(client, settings, message, handler)
    return len(messages)


class Consumer(threading.Thread):
    """Polls the queue until stop() is called. Its state is only in memory: /health reads it."""

    def __init__(
        self,
        client: BaseClient,
        settings: Settings,
        handler: Handler,
        wait_seconds: int = WAIT_SECONDS,
        visibility_timeout: int = VISIBILITY_TIMEOUT_SECONDS,
        retry_delay: float = RETRY_DELAY_SECONDS,
    ):
        super().__init__(name="job-consumer", daemon=True)
        self.client, self.settings, self.handler = client, settings, handler
        self.wait_seconds, self.visibility_timeout, self.retry_delay = wait_seconds, visibility_timeout, retry_delay
        self._stop_event = threading.Event()
        self.state = "not_started"  # then starting, running, waiting_for_queue, stopped

    def start(self) -> None:
        self.state = "starting"
        super().start()

    def stop(self) -> None:
        # Wakes the retry pause at once. A poll in progress ends within wait_seconds.
        self._stop_event.set()
        if self.is_alive():
            self.join(timeout=self.wait_seconds + 5)
        self.state = "stopped"

    def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                poll_once(self.client, self.settings, self.handler, self.wait_seconds, self.visibility_timeout)
            except Exception as exc:  # the thread must never die; only the class name is logged
                # Forget the cached URL: after a moto restart the next try creates the queue again (local).
                queue.clear_queue_url_cache()
                self._change_state("waiting_for_queue", type(exc).__name__)
                self._stop_event.wait(self.retry_delay)
            else:
                self._change_state("running")

    def _change_state(self, state: str, error_class: str = "") -> None:
        # One log line per change, so an outage is one line, not one line per retry.
        if state == self.state:
            return
        previous, self.state = self.state, state
        if state == "waiting_for_queue":
            logger.error("job queue not reachable (%s), retrying every %s s", error_class, self.retry_delay)
        elif previous == "waiting_for_queue":
            logger.info("job queue connected again")
        else:
            logger.info("job queue connected")
