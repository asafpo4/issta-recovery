"""Cases: one case per affected booking, opened in the same transaction as the new disruption."""

import psycopg

from app.messages import conflict_text

# One case per ACTIVE booking with a leg on the flight. The case is OPEN, unless the booking
# already has a case from another disruption: then it is CONTACT (the spec: a second case only
# sends the contact email). The EXISTS sees the cases committed before this statement. The new
# disruption has no cases yet, so the check needs no filter on disruption_id.
# The UNIQUE (booking_id, disruption_id) makes a repeat of the same disruption a no-op.
# Known limit, accepted: two different disruptions of the same booking at the very same moment
# can both see no earlier case and both open OPEN. PR 4 must skip CONTACT cases when it plans
# offers and must send the contact email for them.
OPEN_CASES = """
    INSERT INTO case_ (booking_id, disruption_id, status)
    SELECT DISTINCT s.booking_id, %(disruption_id)s,
           CASE WHEN EXISTS (SELECT 1 FROM case_ c2 WHERE c2.booking_id = s.booking_id)
                THEN 'CONTACT' ELSE 'OPEN' END
    FROM segment s
    JOIN booking b ON b.id = s.booking_id
    WHERE s.flight_id = %(flight_id)s AND b.status = 'ACTIVE'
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
