"""Seat blocks: how many Issta seats a flight has, and how many are already sold."""

from datetime import timezone
from typing import Literal

import psycopg
from fastapi import APIRouter, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, Field, model_validator

from app.db import connect

router = APIRouter(prefix="/seat-blocks", tags=["seat blocks"])

Direction = Literal["D", "A"]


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
