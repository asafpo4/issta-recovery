"""The timers of trips-service: one run does everything that is due at `now`.

1. A case OPEN for 10 minutes: the contact email. Offers that arrive later are ignored (offers.py answers
   "duplicate" because the case is past OPEN and has a notification).
2. An OFFERED case with every alternative expired: CONTACT and the email. The refund link keeps the expiry it
   was given when the offers were stored (14 days, or the new departure time of a delay).
3. suppliers-sim releases the holds that ended, except those of a choice that is still being run.
retry_choices (a separate call, made first) runs the choices that did not finish (choice.py).

Safe to run twice at the same time: each case is changed in its own transaction, which locks the row and
checks it again, so the second run finds nothing to do. The choice (pages.py) locks the same row.
"""

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timedelta

import httpx2
import psycopg

from app.choice import CASE_FACTS, finish_choice
from app.feed import DELAY_5H
from app.messages import delay_no_answer_text, expired_delay_text, expired_text, notification_text, with_hebrew_link
from app.suppliers import ExpireError, expire_holds

log = logging.getLogger(__name__)

OPEN_LIMIT = timedelta(minutes=10)
RETRY_AFTER = timedelta(minutes=1)  # a click that is still running is left alone

STALE_OPEN = "SELECT id FROM case_ WHERE status = 'OPEN' AND opened_at <= %s ORDER BY id"
EXPIRED_OFFERED = """
    SELECT c.id FROM case_ c
    WHERE c.status = 'OFFERED' AND NOT EXISTS (
        SELECT 1 FROM offer o WHERE o.case_id = c.id AND o.kind = 'ALTERNATIVE' AND o.expires_at > %s)
    ORDER BY c.id
"""
WAITING_CHOICE_HOLDS = """
    SELECT o.hold_id FROM case_ c JOIN offer o ON o.id = c.chosen_offer_id
    WHERE c.status = 'CHOSEN' AND o.kind = 'ALTERNATIVE'
    ORDER BY o.id
"""


def _add_email(conn: psycopg.Connection, case_id: int, body: str) -> None:
    conn.execute("INSERT INTO notification (case_id, channel, body) VALUES (%s, 'email', %s)", (case_id, body))


def _close_one_open(conn: psycopg.Connection, case_id: int, now: datetime) -> None:
    with conn.transaction():
        locked = conn.execute(
            "SELECT 1 FROM case_ WHERE id = %s AND status = 'OPEN' AND opened_at <= %s FOR UPDATE",
            (case_id, now - OPEN_LIMIT),
        ).fetchone()
        if locked is None:
            return  # the offers arrived, or another run was first
        flight_number, direction, airport_code, new_time, _, delayed = conn.execute(
            CASE_FACTS, (DELAY_5H, case_id)
        ).fetchone()
        conn.execute("UPDATE case_ SET status = 'CONTACT' WHERE id = %s", (case_id,))
        if delayed:
            body = delay_no_answer_text(flight_number, direction, airport_code, new_time, departed=new_time <= now)
        else:
            body = notification_text([], None, None)
        _add_email(conn, case_id, body)


def _expire_one(conn: psycopg.Connection, case_id: int, now: datetime, base_url: str) -> None:
    with conn.transaction():
        # The lock first, then the checks: a click that held the lock has set CHOSEN by now.
        status = conn.execute("SELECT status FROM case_ WHERE id = %s FOR UPDATE", (case_id,)).fetchone()[0]
        if status != "OFFERED":
            return
        token, token_expires_at = conn.execute(
            "SELECT token, token_expires_at FROM case_ WHERE id = %s", (case_id,)
        ).fetchone()
        flight_number, direction, airport_code, new_time, booking_status, delayed = conn.execute(
            CASE_FACTS, (DELAY_5H, case_id)
        ).fetchone()
        conn.execute("UPDATE case_ SET status = 'CONTACT' WHERE id = %s", (case_id,))
        # No email when the link is already dead (a delayed flight has left, or the refund ran out) or the booking is closed.
        if booking_status != "ACTIVE" or token_expires_at <= now:
            return
        refund = conn.execute(
            "SELECT refund_amount, compensation_amount, hotel FROM offer WHERE case_id = %s AND kind = 'REFUND'",
            (case_id,),
        ).fetchone()
        amount, compensation, hotel = refund or (None, None, None)
        link = f"{base_url.rstrip('/')}/offers/{token}" if refund and token else None
        if delayed:
            body = expired_delay_text(flight_number, direction, airport_code, new_time, link, hotel)
        else:
            body = expired_text(amount, compensation, link, hotel)
        _add_email(conn, case_id, with_hebrew_link(body, link))


def _due(conn: psycopg.Connection, query: str, moment: datetime) -> list:
    with conn.transaction():
        return [row[0] for row in conn.execute(query, (moment,)).fetchall()]


def run_timers(conn: psycopg.Connection, suppliers: httpx2.Client, now: datetime, base_url: str) -> None:
    """Everything that is due at `now`. The connection must have no open transaction."""
    for case_id in _due(conn, STALE_OPEN, now - OPEN_LIMIT):
        _close_one_open(conn, case_id, now)
    for case_id in _due(conn, EXPIRED_OFFERED, now):
        _expire_one(conn, case_id, now, base_url)
    with conn.transaction():
        keep = [int(row[0]) for row in conn.execute(WAITING_CHOICE_HOLDS).fetchall()]
    try:
        expire_holds(suppliers, now, keep)  # no transaction is open during the call
    except ExpireError as exc:
        log.warning("expired holds not released, the next run tries again: %s", exc)


def retry_choices(conn: psycopg.Connection, agent: httpx2.Client, key: str, now: datetime) -> None:
    """Run again every choice that is still CHOSEN. The connection must have no open transaction."""
    query = "SELECT id FROM case_ WHERE status = 'CHOSEN' AND chosen_at <= %s ORDER BY id"
    for case_id in _due(conn, query, now - RETRY_AFTER):
        finish_choice(conn, agent, key, case_id, now, from_timer=True)


class TimerThread(threading.Thread):
    """Calls `run` when the service starts and then every `interval` seconds, until stop()."""

    def __init__(self, run: Callable[[], None], interval: float):
        super().__init__(name="timers", daemon=True)
        self.job, self.interval = run, interval
        self._stop_event = threading.Event()

    def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.job()
            except Exception as exc:  # the thread must never die; only the class name is logged
                log.error("timer run failed: %s", type(exc).__name__)
            self._stop_event.wait(self.interval)

    def stop(self) -> None:
        self._stop_event.set()
        if self.is_alive():
            self.join(timeout=10)
