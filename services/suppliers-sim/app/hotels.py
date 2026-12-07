"""Hotel reservations: one per booking.

The seed only ADDS reservations, so seeding again never undoes a change. A change sends the whole
wanted state (not "add one night"), so sending it twice gives the same result.
"""

from datetime import date

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, model_validator

from app.db import connect

router = APIRouter(prefix="/hotel-reservations", tags=["hotel reservations"])


class _Dates(BaseModel):
    check_in: date
    check_out: date

    @model_validator(mode="after")
    def check_out_after_check_in(self):
        if self.check_out <= self.check_in:
            raise ValueError("check_out must be after check_in")
        return self


class NewReservation(_Dates):
    booking_id: int


class NewReservations(BaseModel):
    reservations: list[NewReservation]


class ReservationState(_Dates):
    late_arrival: bool
    cancelled: bool


class ReservationOut(BaseModel):
    booking_id: int
    original_check_in: date
    original_check_out: date
    check_in: date
    check_out: date
    late_arrival: bool
    status: str


COLUMNS = "booking_id, original_check_in, original_check_out, check_in, check_out, late_arrival, status"


def _out(row) -> ReservationOut:
    return ReservationOut(**dict(zip(ReservationOut.model_fields, row)))


@router.post("")
def add_reservations(body: NewReservations) -> dict[str, int]:
    """Add the reservations that do not exist yet. An existing one is left as it is."""
    with connect() as conn:
        with conn.transaction():
            for r in body.reservations:
                conn.execute(
                    """
                    INSERT INTO hotel_reservation
                        (booking_id, original_check_in, original_check_out, check_in, check_out)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (booking_id) DO NOTHING
                    """,
                    (r.booking_id, r.check_in, r.check_out, r.check_in, r.check_out),
                )
    return {"received": len(body.reservations)}


@router.put("/{booking_id}")
def set_reservation(booking_id: int, body: ReservationState) -> ReservationOut:
    with connect() as conn:
        with conn.transaction():
            row = conn.execute(
                f"""
                UPDATE hotel_reservation
                SET check_in = %s, check_out = %s, late_arrival = %s, status = %s
                WHERE booking_id = %s
                RETURNING {COLUMNS}
                """,
                (body.check_in, body.check_out, body.late_arrival,
                 "CANCELLED" if body.cancelled else "BOOKED", booking_id),
            ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="No reservation for this booking")
    return _out(row)


@router.get("")
def get_reservations(booking_id: list[int] = Query()) -> list[ReservationOut]:
    with connect() as conn:
        rows = conn.execute(
            f"SELECT {COLUMNS} FROM hotel_reservation WHERE booking_id = ANY(%s) ORDER BY booking_id",
            (booking_id,),
        ).fetchall()
    return [_out(row) for row in rows]
