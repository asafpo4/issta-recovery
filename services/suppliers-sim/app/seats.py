"""Seat blocks: how many Issta seats a flight has, and how many are already sold."""

from datetime import timezone
from typing import Literal

import psycopg
from fastapi import APIRouter, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, Field, model_validator

from app.db import connect

router = APIRouter(prefix="/seat-blocks", tags=["seat blocks"])

Direction = Literal["D", "A"]

# The most blocks one search may return. Above it the answer is 422, never a silent cut:
# a cut list would hide candidates and give wrong offers. (Decision of the user, 4.4.)
MAX_SEARCH_RESULTS = 100


class SeatBlockIn(BaseModel):
    flight_number: str = Field(min_length=1)
    direction: Direction
    airport_code: str = Field(min_length=1)
    scheduled_time: AwareDatetime  # a naive datetime is rejected with 422
    total: int = Field(gt=0)
    sold: int = Field(ge=0)

    @model_validator(mode="after")
    def sold_not_above_total(self):
        if self.sold > self.total:
            raise ValueError("sold must not be above total")
        return self


class SeatBlocksIn(BaseModel):
    blocks: list[SeatBlockIn]

    @model_validator(mode="after")
    def no_duplicate_flights(self):
        keys = [(b.flight_number, b.direction, b.scheduled_time) for b in self.blocks]
        if len(keys) != len(set(keys)):
            raise ValueError("the same flight appears twice in one request")
        return self


class SeatBlockOut(BaseModel):
    flight_number: str
    direction: Direction
    airport_code: str
    scheduled_time: AwareDatetime  # always UTC, shown with a "Z"
    total: int
    sold: int
    held: int
    free: int  # 0 for a cancelled flight
    cancelled: bool


@router.put("")
def put_seat_blocks(body: SeatBlocksIn) -> dict[str, int]:
    """Set total and sold of each block. The same request twice changes nothing.

    `held` is never written here: only the hold endpoints change it.
    """
    try:
        with connect() as conn:
            with conn.transaction():  # all blocks are stored, or none
                for b in body.blocks:
                    conn.execute(
                        """
                        INSERT INTO seat_block (flight_number, direction, airport_code, scheduled_time, total, sold)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (flight_number, direction, scheduled_time)
                        DO UPDATE SET airport_code = EXCLUDED.airport_code, total = EXCLUDED.total, sold = EXCLUDED.sold
                        """,
                        (b.flight_number, b.direction, b.airport_code, b.scheduled_time, b.total, b.sold),
                    )
    except psycopg.errors.CheckViolation:
        # The only check that can fail here is sold + held <= total (the rest is checked by the models).
        raise HTTPException(status_code=409, detail="total and sold must leave room for the seats that are held")
    return {"received": len(body.blocks)}


def row_to_block(row) -> SeatBlockOut:
    """One seat_block row (flight_number, direction, airport_code, scheduled_time, total, sold, held, cancelled_at)."""
    number, direction, airport, when, total, sold, held, cancelled_at = row
    return SeatBlockOut(
        flight_number=number,
        direction=direction,
        airport_code=airport,
        scheduled_time=when.astimezone(timezone.utc),
        total=total,
        sold=sold,
        held=held,
        free=0 if cancelled_at is not None else total - sold - held,  # a cancelled flight offers no seats
        cancelled=cancelled_at is not None,
    )


class FlightIn(BaseModel):
    flight_number: str = Field(min_length=1)
    direction: Direction
    scheduled_time: AwareDatetime


@router.post("/cancel")
def cancel_seat_block(body: FlightIn) -> dict[str, str]:
    """trips-service calls this when the flight feed reports a flight, so it is never offered as an alternative.

    Unlike POST /airline/cancellations it sends no webhook: the caller already knows. Safe to repeat:
    COALESCE keeps the first moment. A flight with no block is not an error, there is nothing to offer.
    """
    with connect() as conn:
        with conn.transaction():
            row = conn.execute(
                """
                UPDATE seat_block SET cancelled_at = COALESCE(cancelled_at, now())
                WHERE flight_number = %s AND direction = %s AND scheduled_time = %s
                RETURNING id
                """,
                (body.flight_number, body.direction, body.scheduled_time),
            ).fetchone()
    return {"status": "no_block" if row is None else "cancelled"}


class DelayedBlockIn(FlightIn):
    airport_code: str = Field(min_length=1)
    seats: int = Field(gt=0)


@router.post("/delayed")
def create_delayed_block(body: DelayedBlockIn) -> dict[str, str]:
    """The private block of a delayed flight, at its new time. A block that exists is left exactly as it is,
    so a repeated report never resets its holds or sold seats, and never revives a cancelled flight."""
    with connect() as conn:
        with conn.transaction():
            row = conn.execute(
                """
                INSERT INTO seat_block (flight_number, direction, airport_code, scheduled_time, total, private)
                VALUES (%s, %s, %s, %s, %s, true)
                ON CONFLICT (flight_number, direction, scheduled_time) DO NOTHING
                RETURNING id
                """,
                (body.flight_number, body.direction, body.airport_code, body.scheduled_time, body.seats),
            ).fetchone()
    return {"status": "exists" if row is None else "created"}


# Declared before the single-block GET only for reading order: the paths differ, so they never collide.
@router.get("/search")
def search_seat_blocks(
    direction: Direction,
    airport_code: str = Query(min_length=1),
    from_time: AwareDatetime = Query(alias="from", description="UTC with a Z, inclusive"),
    to_time: AwareDatetime = Query(alias="to", description="UTC with a Z, inclusive"),
) -> list[SeatBlockOut]:
    """The blocks of one airport and direction with from <= scheduled_time <= to, oldest first.

    Cancelled blocks are included (cancelled true, free 0): the caller decides what to do with them.
    """
    if from_time > to_time:
        raise HTTPException(status_code=422, detail="from must not be after to")
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT flight_number, direction, airport_code, scheduled_time, total, sold, held, cancelled_at
            FROM seat_block
            WHERE airport_code = %s AND direction = %s AND scheduled_time >= %s AND scheduled_time <= %s
              AND NOT private
            ORDER BY scheduled_time, flight_number
            LIMIT %s
            """,
            (airport_code, direction, from_time, to_time, MAX_SEARCH_RESULTS + 1),  # one extra row shows "too many"
        ).fetchall()
    if len(rows) > MAX_SEARCH_RESULTS:
        raise HTTPException(status_code=422, detail="too many flights in the window, narrow it")
    return [row_to_block(row) for row in rows]


@router.get("")
def get_seat_block(
    flight_number: str,
    direction: Direction,
    scheduled_time: AwareDatetime = Query(description="UTC with a Z, for example 2026-12-08T08:30:00Z"),
) -> SeatBlockOut:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT flight_number, direction, airport_code, scheduled_time, total, sold, held, cancelled_at
            FROM seat_block
            WHERE flight_number = %s AND direction = %s AND scheduled_time = %s
            """,
            (flight_number, direction, scheduled_time),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="No seat block for this flight")
    return row_to_block(row)
