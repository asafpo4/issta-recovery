"""Run the traveler's choice after it is stored (step 5.4).

Order: (1) the choice was committed as CHOSEN (pages.py). (2) read what to confirm and release, in a short
transaction. (3) call agent-service with NO transaction and NO lock open (the call can take 20 s). (4) in a new
transaction set the case DONE and write the segments, the booking and the confirmation notification.
If the agent fails, the case stays CHOSEN and the traveler presses the same button again: every step is
safe to repeat (agent-service and suppliers-sim answer 200 again).
"""

import logging
from dataclasses import dataclass

import httpx2
import psycopg

from app.agent import AgentError, post_execute
from app.feed import DELAY_5H
from app.messages import confirmation_text_alternative, confirmation_text_refund

log = logging.getLogger(__name__)

PLAN_QUERY = """
    SELECT c.status, c.chosen_offer_id, o.id, o.kind, o.hold_id
    FROM case_ c
    LEFT JOIN offer o ON o.case_id = c.id
    WHERE c.id = %s
    ORDER BY o.id
"""


@dataclass(frozen=True)
class Plan:
    status: str
    confirm_hold_id: int | None  # the chosen alternative's hold; None for a refund
    release_hold_ids: list[int]  # the holds that are not chosen

    @property
    def needs_agent(self) -> bool:
        return self.confirm_hold_id is not None or bool(self.release_hold_ids)


def read_plan(conn: psycopg.Connection, case_id: int) -> Plan:
    """What the agent must do for this case. Reads only, and ends its transaction."""
    rows = conn.execute(PLAN_QUERY, (case_id,)).fetchall()
    conn.rollback()
    status, chosen_offer_id = rows[0][:2]
    # hold_id is text in the table (we stored str(int)); the agent wants whole numbers.
    holds = {offer_id: int(hold_id) for _, _, offer_id, kind, hold_id in rows if kind == "ALTERNATIVE"}
    confirm = holds.get(chosen_offer_id)  # None when the chosen offer is the refund
    return Plan(status, confirm, [hold for offer_id, hold in holds.items() if offer_id != chosen_offer_id])


def _complete(conn: psycopg.Connection, case_id: int) -> bool:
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

    kind, flight_id, refund, compensation, number, direction, airport, when, half = conn.execute(
        """
        SELECT o.kind, o.flight_id, o.refund_amount, o.compensation_amount,
               f.flight_number, f.direction, f.airport_code, f.scheduled_time, o.half_compensation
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
        text = confirmation_text_alternative(number, direction, airport, when, compensation, half)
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
        text = confirmation_text_refund(refund, compensation, delayed=disruption_type == DELAY_5H)

    conn.execute("INSERT INTO notification (case_id, channel, body) VALUES (%s, 'email', %s)", (case_id, text))
    return True


def complete(conn: psycopg.Connection, case_id: int) -> bool:
    """Set the case DONE and write the rest in ONE transaction. True = the case is DONE afterwards.

    False = a segment did not match: everything is rolled back, the case stays CHOSEN, the case id is logged.
    The caller passes a connection with no open transaction.
    """
    try:
        done = _complete(conn, case_id)
    except BaseException:
        conn.rollback()
        raise
    if done:
        conn.commit()
    else:
        conn.rollback()
        log.warning("choose case=%s: the segments do not match the choice, nothing was written", case_id)
    return done


def finish_choice(conn: psycopg.Connection, agent: httpx2.Client, key: str, case_id: int) -> bool:
    """Run the saga, then complete. True = the case is DONE. False = it stays CHOSEN (the page says so)."""
    plan = read_plan(conn, case_id)
    if plan.status == "DONE":
        return True  # the same choice again: nothing to call, nothing to write
    if plan.status != "CHOSEN":
        return False
    if plan.needs_agent:
        try:
            post_execute(agent, key, case_id, plan.confirm_hold_id, plan.release_hold_ids, f"x{case_id}")
        except AgentError as exc:
            log.warning("choose case=%s: agent-service did not finish: %s", case_id, exc)
            return False
    return complete(conn, case_id)
