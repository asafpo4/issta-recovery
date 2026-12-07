"""Cases: one case per affected booking, opened in the same transaction as the new disruption."""

from datetime import datetime

import psycopg

from app.messages import (
    cancel_notice_text,
    conflict_text,
    delay_2h_text,
    departed_delay_text,
    early_text,
    notification_text,
)

# One case per ACTIVE booking with a leg on the flight. The case is OPEN, unless the booking
# already has a case from another disruption: then it is CONTACT (the spec: a second case only
# sends the contact email). An INFORMED case (a delay of 2h) does not count: it had no offers, so a
# later disruption of the other flight must still get them. The EXISTS sees the cases committed before this statement. The new
# disruption has no cases yet, so the check needs no filter on disruption_id.
# ORDER BY: case numbers follow booking numbers, so "the lower case number first" is not left to chance.
# The UNIQUE (booking_id, disruption_id) makes a repeat of the same disruption a no-op.
# Known limit, accepted: two different disruptions of the same booking at the very same moment
# can both see no earlier case and both open OPEN. PR 4 must skip CONTACT cases when it plans
# offers and must send the contact email for them.
OPEN_CASES = """
    INSERT INTO case_ (booking_id, disruption_id, status)
    SELECT DISTINCT s.booking_id, %(disruption_id)s,
           CASE WHEN EXISTS (SELECT 1 FROM case_ c2 WHERE c2.booking_id = s.booking_id AND c2.status <> 'INFORMED')
                THEN 'CONTACT' ELSE 'OPEN' END
    FROM segment s
    JOIN booking b ON b.id = s.booking_id
    WHERE s.flight_id = %(flight_id)s AND b.status = 'ACTIVE'
    ORDER BY s.booking_id
    ON CONFLICT (booking_id, disruption_id) DO NOTHING
"""

# The legs of the cancelled flight, for ACTIVE bookings only, so the data matches reality.
CANCEL_SEGMENTS = """
    UPDATE segment s
    SET status = 'cancelled'
    FROM booking b
    WHERE b.id = s.booking_id AND s.flight_id = %(flight_id)s AND b.status = 'ACTIVE'
"""


def open_cases(conn: psycopg.Connection, disruption_id: int, flight_id: int) -> int:
    """Open the cases of a new disruption and mark the flight's legs cancelled. Returns the cases opened.

    Does not commit: the caller (record_disruption) runs this inside its transaction, so the
    cases and the disruption are committed together or not at all.
    """
    opened = conn.execute(OPEN_CASES, {"disruption_id": disruption_id, "flight_id": flight_id}).rowcount
    conn.execute(CANCEL_SEGMENTS, {"flight_id": flight_id})
    return opened


# The feed disagrees with itself: every affected booking gets a CONTACT case at once.
OPEN_CONFLICT_CASES = """
    INSERT INTO case_ (booking_id, disruption_id, status)
    SELECT DISTINCT s.booking_id, %(disruption_id)s::bigint, 'CONTACT'
    FROM segment s
    JOIN booking b ON b.id = s.booking_id
    WHERE s.flight_id = %(flight_id)s AND b.status = 'ACTIVE'
    ON CONFLICT (booking_id, disruption_id) DO NOTHING
    RETURNING id
"""


def open_conflict_cases(conn: psycopg.Connection, disruption_id: int, flight_id: int) -> int:
    """Open the cases of a CONFLICT disruption, each with its notification. Returns the cases opened.

    No job and no agent: there is nothing to plan, so trips-service writes the notification itself.
    The legs stay as they are, because we do not know that the flight is cancelled. Does not commit.
    """
    cases = conn.execute(OPEN_CONFLICT_CASES, {"disruption_id": disruption_id, "flight_id": flight_id}).fetchall()
    flight = conn.execute(
        "SELECT flight_number, direction, airport_code, scheduled_time FROM flight WHERE id = %s", (flight_id,)
    ).fetchone()
    body = conflict_text(*flight)
    for (case_id,) in cases:
        conn.execute("INSERT INTO notification (case_id, channel, body) VALUES (%s, 'email', %s)", (case_id, body))
    return len(cases)


# One case per ACTIVE booking with a leg on the flight, with the given status. No job and no agent.
NOTICE_CASES = """
    INSERT INTO case_ (booking_id, disruption_id, status)
    SELECT DISTINCT s.booking_id, %(disruption_id)s::bigint, %(status)s::text
    FROM segment s
    JOIN booking b ON b.id = s.booking_id
    WHERE s.flight_id = %(flight_id)s AND b.status = 'ACTIVE'
    ON CONFLICT (booking_id, disruption_id) DO NOTHING
    RETURNING id
"""


def _flight_row(conn: psycopg.Connection, flight_id: int):
    return conn.execute(
        "SELECT flight_number, direction, airport_code, scheduled_time FROM flight WHERE id = %s", (flight_id,)
    ).fetchone()


def _open_notice(conn: psycopg.Connection, disruption_id: int, flight_id: int, status: str, body: str) -> int:
    """Open one case per booking with the given status, and store the same notification for each. Returns the count."""
    cases = conn.execute(
        NOTICE_CASES, {"disruption_id": disruption_id, "flight_id": flight_id, "status": status}
    ).fetchall()
    for (case_id,) in cases:
        conn.execute("INSERT INTO notification (case_id, channel, body) VALUES (%s, 'email', %s)", (case_id, body))
    return len(cases)


def open_informed_cases(conn: psycopg.Connection, disruption_id: int, flight_id: int) -> int:
    """A delay of 2h to under 5h: INFORMED cases with the rights text (new time from the disruption). Does not commit."""
    new_time = conn.execute("SELECT new_time FROM disruption WHERE id = %s", (disruption_id,)).fetchone()[0]
    body = delay_2h_text(*_flight_row(conn, flight_id)[:3], new_time)
    return _open_notice(conn, disruption_id, flight_id, "INFORMED", body)


def open_early_cases(conn: psycopg.Connection, disruption_id: int, flight_id: int) -> int:
    """An early departure of more than 5h: CONTACT cases with the rights text. Does not commit."""
    new_time = conn.execute("SELECT new_time FROM disruption WHERE id = %s", (disruption_id,)).fetchone()[0]
    flight_number, direction, airport_code, scheduled_time = _flight_row(conn, flight_id)
    body = early_text(flight_number, direction, airport_code, new_time, scheduled_time)
    return _open_notice(conn, disruption_id, flight_id, "CONTACT", body)


# The legs on the delayed flight, only for the travelers of this disruption who moved to it.
CANCEL_MOVED_SEGMENTS = """
    UPDATE segment s
    SET status = 'cancelled'
    FROM case_ c
    WHERE c.disruption_id = %(disruption_id)s AND c.booking_id = s.booking_id AND s.flight_id = %(flight_id)s
"""


def add_cancel_notice(
    conn: psycopg.Connection, disruption_id: int, flight_id: int, *, delayed_to: datetime | None = None
) -> int:
    """A cancellation after an early departure or a delay: one notice per case, once; the legs are cancelled.

    A traveler who already moved to another flight, or was refunded, is not told. delayed_to is the new time of a
    delay of 8h or more: a traveler who chose that delayed flight IS told, because it is the one cancelled.

    Returns how many notices were added (0 when they were already sent). Does not commit.
    """
    flight_number, direction, airport_code, _ = _flight_row(conn, flight_id)
    moved = None
    if delayed_to is not None:  # the row exists only when an offer was made on the delayed flight
        moved = conn.execute(
            "SELECT id FROM flight WHERE flight_number = %s AND direction = %s AND scheduled_time = %s",
            (flight_number, direction, delayed_to),
        ).fetchone()
    flight_ids = [flight_id] + ([moved[0]] if moved else [])
    body = cancel_notice_text(flight_number, direction, airport_code)
    added = conn.execute(
        """
        INSERT INTO notification (case_id, channel, body)
        SELECT c.id, 'email', %(body)s FROM case_ c
        WHERE c.disruption_id = %(disruption_id)s
          AND EXISTS (SELECT 1 FROM segment s JOIN booking b ON b.id = s.booking_id
                      WHERE s.booking_id = c.booking_id AND s.flight_id = ANY(%(flight_ids)s) AND b.status = 'ACTIVE')
          AND NOT EXISTS (SELECT 1 FROM notification n WHERE n.case_id = c.id AND n.body = %(body)s)
        RETURNING id
        """,
        {"body": body, "disruption_id": disruption_id, "flight_ids": flight_ids},
    ).fetchall()
    conn.execute(CANCEL_SEGMENTS, {"flight_id": flight_id})
    if moved:
        conn.execute(CANCEL_MOVED_SEGMENTS, {"disruption_id": disruption_id, "flight_id": moved[0]})
    return len(added)


# A delayed flight still flies, on another time: its legs are not cancelled.
DELAY_SEGMENTS = """
    UPDATE segment s
    SET status = 'time_changed'
    FROM booking b
    WHERE b.id = s.booking_id AND s.flight_id = %(flight_id)s AND b.status = 'ACTIVE'
"""


def _delayed(conn: psycopg.Connection, disruption_id: int, flight_id: int) -> tuple:
    """(flight number, direction, airport, new time) of a delayed flight."""
    new_time = conn.execute("SELECT new_time FROM disruption WHERE id = %s", (disruption_id,)).fetchone()[0]
    return (*_flight_row(conn, flight_id)[:3], new_time)


def open_delayed_cases(conn: psycopg.Connection, disruption_id: int, flight_id: int) -> None:
    """A delay of 5h: cases like a cancellation (the job plans the offers), the legs 'time_changed'. Does not commit."""
    conn.execute(OPEN_CASES, {"disruption_id": disruption_id, "flight_id": flight_id})
    conn.execute(DELAY_SEGMENTS, {"flight_id": flight_id})


def open_departed_cases(conn: psycopg.Connection, disruption_id: int, flight_id: int) -> None:
    """A delay of 5h learned after the new time: CONTACT cases with their email, no job. Does not commit."""
    body = departed_delay_text(*_delayed(conn, disruption_id, flight_id))
    _open_notice(conn, disruption_id, flight_id, "CONTACT", body)
    conn.execute(DELAY_SEGMENTS, {"flight_id": flight_id})


# The INFORMED cases of a replaced delay of 2h. CONTACT when the new report allows no offers (departed), or
# when the booking has a real case for another flight; otherwise OPEN.
REOPEN_INFORMED = """
    UPDATE case_ c
    SET status = CASE WHEN %(departed)s::boolean OR EXISTS (
                     SELECT 1 FROM case_ o
                     WHERE o.booking_id = c.booking_id AND o.id <> c.id AND o.status <> 'INFORMED')
                 THEN 'CONTACT' ELSE 'OPEN' END,
        opened_at = now()
    WHERE c.disruption_id = %(disruption_id)s AND c.status = 'INFORMED'
    RETURNING c.id, c.status
"""


def reopen_informed_cases(
    conn: psycopg.Connection, disruption_id: int, flight_id: int, *, departed: bool, delayed: bool
) -> None:
    """Turn the INFORMED cases into cases of the new report. Call after the disruption row is updated.

    A case that becomes CONTACT gets its email HERE: it already has the delay notice, so the empty offer list
    that agent-service posts for it would be taken for a repeat.
    """
    changed = conn.execute(REOPEN_INFORMED, {"disruption_id": disruption_id, "departed": departed}).fetchall()
    contacts = [case_id for case_id, status in changed if status == "CONTACT"]
    if not contacts:
        return
    if departed:
        body = departed_delay_text(*_delayed(conn, disruption_id, flight_id))
    else:
        body = notification_text([], None, None, delayed=_delayed(conn, disruption_id, flight_id) if delayed else None)
    for case_id in contacts:
        conn.execute("INSERT INTO notification (case_id, channel, body) VALUES (%s, 'email', %s)", (case_id, body))
