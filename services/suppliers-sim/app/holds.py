"""Seat holds: seats kept for one case on one flight until the traveler chooses.

Seat safety is enforced by the database: seat_block has CHECK (sold + held <= total).
Every change of `held` is an UPDATE done inside the database (held = held + n),
so two requests for the last seats are serialized by the row lock and the second one
fails on the CHECK. That failure becomes a 409.
"""

from datetime import datetime, timezone

import psycopg
from fastapi import APIRouter, HTTPException, Response
from pydantic import AwareDatetime, BaseModel, Field

from app.config import get_settings
from app.db import connect
from app.seats import Direction

router = APIRouter(prefix="/seat-holds", tags=["seat holds"])


class HoldIn(BaseModel):
    case_id: str = Field(min_length=1)
    flight_number: str = Field(min_length=1)
    direction: Direction
    scheduled_time: AwareDatetime  # a naive datetime is rejected with 422
    passengers: int = Field(ge=1)
    expires_at: AwareDatetime  # POST /seat-holds/expire releases the hold after this time


class HoldOut(BaseModel):
    id: int
    case_id: str
    flight_number: str
    direction: Direction
    scheduled_time: AwareDatetime  # all times are UTC, shown with a "Z"
    passengers: int
    status: str
    created_at: AwareDatetime
    expires_at: AwareDatetime


HOLD_SELECT = """
    SELECT h.id, h.case_id, b.flight_number, b.direction, b.scheduled_time,
           h.passengers, h.status, h.created_at, h.expires_at
    FROM seat_hold h JOIN seat_block b ON b.id = h.seat_block_id
    WHERE h.id = %s
"""


def read_hold(conn: psycopg.Connection, hold_id: int) -> HoldOut | None:
    """Read one hold with its flight, or None if the id does not exist."""
    row = conn.execute(HOLD_SELECT, (hold_id,)).fetchone()
    if row is None:
        return None
    hold_id, case_id, number, direction, when, passengers, status, created, expires = row
    return HoldOut(
        id=hold_id,
        case_id=case_id,
        flight_number=number,
        direction=direction,
        scheduled_time=when.astimezone(timezone.utc),
        passengers=passengers,
        status=status,
        created_at=created.astimezone(timezone.utc),
        expires_at=expires.astimezone(timezone.utc),
    )


@router.post("", status_code=201)
def create_hold(body: HoldIn, response: Response) -> HoldOut:
    """Keep seats for a case. The same case and flight again returns the same hold (200)."""
    try:
        with connect() as conn:
            with conn.transaction():  # the hold row and the new `held` are saved together, or neither
                block = conn.execute(
                    "SELECT id, cancelled_at FROM seat_block WHERE flight_number = %s AND direction = %s AND scheduled_time = %s",
                    (body.flight_number, body.direction, body.scheduled_time),
                ).fetchone()
                if block is None:
                    raise HTTPException(status_code=404, detail="No seat block for this flight")
                block_id, cancelled_at = block
                if cancelled_at is not None:
                    raise HTTPException(status_code=409, detail="This flight is cancelled")

                # The unique key (case, flight) decides who is new. A same-key request
                # at the same moment waits here, then finds the row and inserts nothing.
                new = conn.execute(
                    """
                    INSERT INTO seat_hold (seat_block_id, case_id, passengers, expires_at)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (case_id, seat_block_id) DO NOTHING
                    RETURNING id
                    """,
                    (block_id, body.case_id, body.passengers, body.expires_at),
                ).fetchone()
                if new is not None:
                    hold_id = new[0]
                    # Only the winner of the key adds seats. If there are not enough,
                    # the CHECK fails and the whole transaction (also the new hold row) is undone.
                    conn.execute("UPDATE seat_block SET held = held + %s WHERE id = %s", (body.passengers, block_id))
                else:
                    hold_id = conn.execute(
                        "SELECT id FROM seat_hold WHERE case_id = %s AND seat_block_id = %s",
                        (body.case_id, block_id),
                    ).fetchone()[0]
                    response.status_code = 200  # the hold already existed, nothing changed
                hold = read_hold(conn, hold_id)
    except psycopg.errors.CheckViolation:
        raise HTTPException(status_code=409, detail="Not enough free seats on this flight")
    return hold


# A seat on a cancelled flight cannot be confirmed. Only a HELD hold is checked: the UPDATE below matches nothing
# else, so a repeated confirm of a CONFIRMED hold still answers 200.
FLIGHT_FLIES = " AND NOT EXISTS (SELECT 1 FROM seat_block b WHERE b.id = seat_block_id AND b.cancelled_at IS NOT NULL)"


def finish_hold(hold_id: int, new_status: str, block_update: str, only_if: str = "") -> HoldOut:
    """Move a HELD hold to new_status and update its block. Safe to repeat.

    The UPDATE ... WHERE status = 'HELD' matches once. A second or concurrent call
    matches nothing and only reads the hold: the same final status is a repeat (200),
    the other final status is a conflict (409).
    """
    with connect() as conn:
        with conn.transaction():
            row = conn.execute(
                "UPDATE seat_hold SET status = %s WHERE id = %s AND status = 'HELD'" + only_if
                + " RETURNING seat_block_id, passengers",
                (new_status, hold_id),
            ).fetchone()
            if row is not None:
                conn.execute(block_update, {"block_id": row[0], "n": row[1]})
            hold = read_hold(conn, hold_id)
    if hold is None:
        raise HTTPException(status_code=404, detail="No such hold")
    if hold.status == "HELD":  # still HELD after the UPDATE: only_if refused it
        raise HTTPException(status_code=409, detail="This flight is cancelled")
    if hold.status != new_status:
        raise HTTPException(status_code=409, detail=f"The hold is already {hold.status}")
    return hold


class ExpireIn(BaseModel):
    keep_hold_ids: list[int]  # never released: choices of travelers that are still being run
    now: AwareDatetime | None = None  # used only with APP_ENV=local (the demo moves the clock)


# One statement: the holds are marked and their seats freed together. A hold that is confirmed at the same
# moment is locked by one of the two, and the other then sees that it is no longer HELD.
EXPIRE = """
    WITH ended AS (
        UPDATE seat_hold SET status = 'RELEASED'
        WHERE status = 'HELD' AND expires_at <= %(now)s AND NOT (id = ANY(%(keep)s::bigint[]))
        RETURNING seat_block_id, passengers
    ), freed AS (
        UPDATE seat_block b SET held = b.held - e.n
        FROM (SELECT seat_block_id, SUM(passengers) AS n FROM ended GROUP BY seat_block_id) e
        WHERE b.id = e.seat_block_id
    )
    SELECT count(*) FROM ended
"""


@router.post("/expire")
def expire_holds(body: ExpireIn) -> dict[str, int]:
    """Release every hold whose time ended. Safe to repeat."""
    # Outside local a caller must not be able to end holds early by sending a later time.
    now = body.now if body.now and get_settings().app_env == "local" else datetime.now(timezone.utc)
    with connect() as conn:
        with conn.transaction():
            released = conn.execute(EXPIRE, {"now": now, "keep": body.keep_hold_ids}).fetchone()[0]
    return {"released": released}


@router.post("/{hold_id}/confirm")
def confirm_hold(hold_id: int) -> HoldOut:
    """The traveler chose this flight: the held seats become sold seats."""
    return finish_hold(
        hold_id,
        "CONFIRMED",
        "UPDATE seat_block SET held = held - %(n)s, sold = sold + %(n)s WHERE id = %(block_id)s",
        only_if=FLIGHT_FLIES,
    )


@router.post("/{hold_id}/release")
def release_hold(hold_id: int) -> HoldOut:
    """The hold is not needed: the held seats are free again."""
    return finish_hold(
        hold_id,
        "RELEASED",
        "UPDATE seat_block SET held = held - %(n)s WHERE id = %(block_id)s",
    )
