"""Run the traveler's choice after it is stored (step 5.4).

Order: (1) the choice was committed as CHOSEN (pages.py). (2) read what to confirm and release, in a short
transaction. (3) call agent-service with NO transaction and NO lock open (the call can take 20 s). (4) in a new
transaction set the case DONE and write the segments, the booking and the confirmation notification.
Every step is safe to repeat (agent-service and suppliers-sim answer 200 again). If the agent fails:
- 409 (the chosen hold is lost): the choice fails at once.
- anything else: the case stays CHOSEN. The traveler may press the button again, and the timer retries.
  After 3 failed TIMER retries: if the seat was not confirmed the choice fails, and if only releases failed
  (or it is a refund) the case is finished anyway.
A failed choice is CONTACT with no chosen offer: the refund can still be chosen, no alternative can.

The hotel (step 17.5): the chosen offer holds the wanted reservation, and agent-service sets it after the seat.
A confirmed seat is never undone because of the hotel: after 3 timer tries the case is DONE and the traveler is
asked to contact us about the hotel.
"""

import logging
from dataclasses import dataclass
from datetime import datetime

import httpx2
import psycopg

from app.agent import AgentConflict, AgentError, post_execute
from app.config import get_settings
from app.feed import DELAY_5H
from app.messages import (
    HOTEL_CONTACT,
    confirmation_text_alternative,
    confirmation_text_refund,
    failed_choice_text,
    failed_delay_choice_text,
    with_hebrew_link,
)

log = logging.getLogger(__name__)

PLAN_QUERY = """
    SELECT c.status, c.chosen_offer_id, o.id, o.kind, o.hold_id, o.hotel, c.booking_id
    FROM case_ c
    LEFT JOIN offer o ON o.case_id = c.id
    WHERE c.id = %s
    ORDER BY o.id
"""


MAX_TIMER_TRIES = 3

# The flight and the booking of a case. delayed: a delay whose legs are still 'time_changed' (a cancellation that
# follows a delay cancels the legs). Parameters: DELAY_5H, case id. timers.py uses it too.
CASE_FACTS = """
    SELECT f.flight_number, f.direction, f.airport_code, d.new_time, b.status,
           d.type = %s AND EXISTS (SELECT 1 FROM segment s WHERE s.booking_id = c.booking_id
                                   AND s.flight_id = d.flight_id AND s.status = 'time_changed')
    FROM case_ c
    JOIN booking b ON b.id = c.booking_id
    JOIN disruption d ON d.id = c.disruption_id
    JOIN flight f ON f.id = d.flight_id
    WHERE c.id = %s
"""


@dataclass(frozen=True)
class Plan:
    status: str
    confirm_hold_id: int | None  # the chosen alternative's hold; None for a refund
    release_hold_ids: list[int]  # the holds that are not chosen
    hotel: dict | None = None  # the wanted reservation; None for a flight-only booking or an older offer

    @property
    def needs_agent(self) -> bool:
        return self.confirm_hold_id is not None or bool(self.release_hold_ids) or self.hotel is not None


def read_plan(conn: psycopg.Connection, case_id: int) -> Plan:
    """What the agent must do for this case. Reads only, and ends its transaction."""
    rows = conn.execute(PLAN_QUERY, (case_id,)).fetchall()
    conn.rollback()
    status, chosen_offer_id = rows[0][:2]
    # hold_id is text in the table (we stored str(int)); the agent wants whole numbers.
    holds = {offer_id: int(hold_id) for _, _, offer_id, kind, hold_id, _, _ in rows if kind == "ALTERNATIVE"}
    confirm = holds.get(chosen_offer_id)  # None when the chosen offer is the refund
    hotel = None
    for _, _, offer_id, _, _, target, booking_id in rows:
        if offer_id == chosen_offer_id and target is not None:
            wanted = ("check_in", "check_out", "late_arrival", "cancelled")
            hotel = {"booking_id": booking_id, **{name: target[name] for name in wanted}}
    return Plan(status, confirm, [hold for offer_id, hold in holds.items() if offer_id != chosen_offer_id], hotel)


def _complete(conn: psycopg.Connection, case_id: int, hotel_ok: bool) -> bool:
    # The conditional UPDATE takes the row lock. A second request waits, re-checks status = 'CHOSEN', changes
    # nothing, and writes nothing below: one winner, one notification.
    row = conn.execute(
        "UPDATE case_ SET status = 'DONE' WHERE id = %s AND status = 'CHOSEN' "
        "RETURNING booking_id, disruption_id, chosen_offer_id",
        (case_id,),
    ).fetchone()
    if row is None:
        return True  # another request finished it first
    booking_id, disruption_id, offer_id = row

    kind, flight_id, refund, compensation, number, direction, airport, when, half, hotel = conn.execute(
        """
        SELECT o.kind, o.flight_id, o.refund_amount, o.compensation_amount,
               f.flight_number, f.direction, f.airport_code, f.scheduled_time, o.half_compensation, o.hotel
        FROM offer o LEFT JOIN flight f ON f.id = o.flight_id
        WHERE o.id = %s
        """,
        (offer_id,),
    ).fetchone()
    # The leg of this booking that was on the disrupted flight: 'cancelled', or 'time_changed' for a delay.
    leg_row = conn.execute(
        "SELECT s.leg, d.type FROM segment s JOIN disruption d ON d.flight_id = s.flight_id "
        "WHERE d.id = %s AND s.booking_id = %s",
        (disruption_id, booking_id),
    ).fetchone()
    if leg_row is None:
        return False
    leg, disruption_type = leg_row

    if kind == "ALTERNATIVE":
        # The same leg now flies on the chosen flight. A segment in another state is not what this choice
        # was made for.
        changed = conn.execute(
            "UPDATE segment SET flight_id = %s, status = 'confirmed' "
            "WHERE booking_id = %s AND leg = %s AND status IN ('cancelled', 'time_changed')",
            (flight_id, booking_id, leg),
        ).rowcount
        if changed != 1:
            return False
        text = confirmation_text_alternative(number, direction, airport, when, compensation, half,
                                             hotel if hotel_ok else None)
    else:
        # A refunded traveler does not fly this leg: 'cancelled' also frees its seat in the count of sold seats.
        if not conn.execute(
            "UPDATE segment SET status = 'cancelled' "
            "WHERE booking_id = %s AND leg = %s AND status IN ('cancelled', 'time_changed')",
            (booking_id, leg),
        ).rowcount:
            return False
        if leg == "outbound":
            # Spec: before the trip the return seat is cancelled. Only a 'confirmed' return changes.
            conn.execute(
                "UPDATE segment SET status = 'cancelled' WHERE booking_id = %s AND leg = 'return' AND status = 'confirmed'",
                (booking_id,),
            )
        conn.execute("UPDATE booking SET status = 'REFUNDED' WHERE id = %s", (booking_id,))
        text = confirmation_text_refund(refund, compensation, delayed=disruption_type == DELAY_5H,
                                        hotel=hotel if hotel_ok else None, return_leg=leg == "return")

    bodies = [text]
    if hotel is not None:
        if hotel_ok:  # our stay now says what the reservation says
            conn.execute(
                "UPDATE hotel_stay SET check_in = %s, check_out = %s, cancelled = %s WHERE booking_id = %s",
                (hotel["check_in"], hotel["check_out"], hotel["cancelled"], booking_id),
            )
        else:
            conn.execute("UPDATE case_ SET hotel_failed = true WHERE id = %s", (case_id,))
            bodies.append(HOTEL_CONTACT)
    for body in bodies:
        conn.execute("INSERT INTO notification (case_id, channel, body) VALUES (%s, 'email', %s)", (case_id, body))
    return True


def complete(conn: psycopg.Connection, case_id: int, hotel_ok: bool = True) -> bool:
    """Set the case DONE and write the rest in ONE transaction. True = the case is DONE afterwards.

    False = a segment did not match: everything is rolled back, the case stays CHOSEN, the case id is logged.
    The caller passes a connection with no open transaction.
    """
    try:
        done = _complete(conn, case_id, hotel_ok)
    except BaseException:
        conn.rollback()
        raise
    if done:
        conn.commit()
    else:
        conn.rollback()
        log.warning("choose case=%s: the segments do not match the choice, nothing was written", case_id)
    return done


def _fail(conn: psycopg.Connection, case_id: int, now: datetime) -> bool:
    """CHOSEN back to CONTACT, with the email, in one transaction. False = another request got there first."""
    with conn.transaction():
        row = conn.execute(
            "UPDATE case_ SET status = 'CONTACT', chosen_offer_id = NULL, chosen_at = NULL, choice_attempts = 0 "
            "WHERE id = %s AND status = 'CHOSEN' RETURNING token, token_expires_at",
            (case_id,),
        ).fetchone()
        if row is None:
            return False
        token, token_expires_at = row
        flight_number, direction, airport_code, new_time, _, delayed = conn.execute(
            CASE_FACTS, (DELAY_5H, case_id)
        ).fetchone()
        refund = conn.execute(
            "SELECT refund_amount, compensation_amount, hotel FROM offer WHERE case_id = %s AND kind = 'REFUND'",
            (case_id,),
        ).fetchone()
        amount, compensation, hotel = refund or (None, None, None)
        link = None
        if refund and token and token_expires_at > now:
            link = f"{get_settings().public_base_url.rstrip('/')}/offers/{token}"
        if delayed and new_time > now:
            body = failed_delay_choice_text(flight_number, direction, airport_code, new_time, link, hotel)
        else:
            body = failed_choice_text(*((amount, compensation) if link else (None, None)), link, hotel)
        body = with_hebrew_link(body, link)
        conn.execute("INSERT INTO notification (case_id, channel, body) VALUES (%s, 'email', %s)", (case_id, body))
    return True


def fail_choice(conn: psycopg.Connection, agent: httpx2.Client, key: str, case_id: int, plan: Plan, now: datetime) -> None:
    """Undo the choice, then release its holds. The release is best effort: a hold left over ends by itself."""
    if not _fail(conn, case_id, now):
        return
    holds = ([plan.confirm_hold_id] if plan.confirm_hold_id is not None else []) + plan.release_hold_ids
    if holds:
        try:
            post_execute(agent, key, case_id, None, sorted(holds), f"x{case_id}")
        except AgentError as exc:
            log.warning("choose case=%s: the holds of the failed choice were not all released: %s", case_id, exc)


def _count_try(conn: psycopg.Connection, case_id: int) -> int:
    """One more failed timer retry. Returns the count, or 0 when the case is no longer CHOSEN."""
    with conn.transaction():
        row = conn.execute(
            "UPDATE case_ SET choice_attempts = choice_attempts + 1 WHERE id = %s AND status = 'CHOSEN' "
            "RETURNING choice_attempts",
            (case_id,),
        ).fetchone()
    return row[0] if row else 0


def _remember_seat(conn: psycopg.Connection, case_id: int) -> None:
    with conn.transaction():
        conn.execute("UPDATE case_ SET seat_confirmed = true WHERE id = %s", (case_id,))


def _seat_confirmed(conn: psycopg.Connection, case_id: int) -> bool:
    with conn.transaction():
        return conn.execute("SELECT seat_confirmed FROM case_ WHERE id = %s", (case_id,)).fetchone()[0]


def finish_choice(
    conn: psycopg.Connection, agent: httpx2.Client, key: str, case_id: int, now: datetime, from_timer: bool = False
) -> bool:
    """Run the saga, then complete. True = the case is DONE. False = it is still CHOSEN, or the choice failed."""
    plan = read_plan(conn, case_id)
    if plan.status == "DONE":
        return True  # the same choice again: nothing to call, nothing to write
    if plan.status != "CHOSEN":
        return False
    hotel_ok = True
    if plan.needs_agent:
        try:
            post_execute(agent, key, case_id, plan.confirm_hold_id, plan.release_hold_ids, f"x{case_id}", plan.hotel)
        except AgentConflict as exc:
            log.warning("choose case=%s: the choice failed: %s", case_id, exc)
            fail_choice(conn, agent, key, case_id, plan, now)
            return False
        except AgentError as exc:
            log.warning("choose case=%s: agent-service did not finish: %s", case_id, exc)
            if plan.confirm_hold_id is not None and exc.confirmed == plan.confirm_hold_id:
                _remember_seat(conn, case_id)  # a later try may not reach the supplier at all
            if not from_timer or _count_try(conn, case_id) < MAX_TIMER_TRIES:
                return False
            # The last try. Without a seat to confirm (a refund), or with the seat confirmed, finish: holds that
            # were not released end by themselves. Otherwise the traveler has no seat.
            if plan.confirm_hold_id is not None and not _seat_confirmed(conn, case_id):
                fail_choice(conn, agent, key, case_id, plan, now)
                return False
            hotel_ok = exc.hotel_done
    return complete(conn, case_id, hotel_ok)
