"""The job format version 1, as trips-service sends it (trips-service/app/jobs.py builds it).

The consumer parses every message into these models. Anything that does not fit is refused:
unknown fields, an unknown version or type, a time that is not UTC, a price that is not text.
"""

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)


def _must_be_utc(value):
    # AwareDatetime already refuses a time with no offset. Here only offset 0 (Z or +00:00) passes.
    if value.utcoffset().total_seconds() != 0:
        raise ValueError("the time must be UTC")
    return value


def _price_from_text(value):
    # Money is text in the job ("500.00"). A JSON number would already have gone through a float.
    if not isinstance(value, str):
        raise ValueError("the price must be text")
    try:
        price = Decimal(value)
    except InvalidOperation:
        raise ValueError("the price is not a number") from None
    if not price.is_finite() or price < 0:
        raise ValueError("the price must be a finite number, not below 0")
    return price


UtcDateTime = Annotated[AwareDatetime, AfterValidator(_must_be_utc)]
Price = Annotated[Decimal, BeforeValidator(_price_from_text)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Flight(_Strict):
    flight_number: str
    direction: Literal["D", "A"]
    airport_code: str
    scheduled_time: UtcDateTime


class HotelStay(_Strict):
    """The hotel stay of one booking. After free_cancel_until, dropped nights cost one night."""

    check_in: date
    check_out: date
    nightly_price: Price  # the whole booking
    free_cancel_until: date

    @model_validator(mode="after")
    def at_least_one_night(self):
        if self.check_out <= self.check_in:
            raise ValueError("check_out must be after check_in")
        return self


class CaseInfo(_Strict):
    case_id: int
    status: Literal["OPEN", "CONTACT"]
    booking_id: int
    passenger_count: Annotated[int, Field(ge=1)]
    package_price: Price
    leg: Literal["outbound", "return"]
    hotel: HotelStay | None = None  # None: flight only (also jobs made before hotels existed)


class Job(_Strict):
    version: Literal[1]
    type: Literal["CANCELLED", "DELAY_5H"]
    new_time: UtcDateTime | None = None  # the new departure time: DELAY_5H, or CANCELLED for a delay of 8h or more
    disruption_id: int
    flight: Flight
    notice_at: UtcDateTime
    cases: list[CaseInfo]

    @model_validator(mode="after")
    def new_time_belongs_to_a_delay(self):
        if self.type == "DELAY_5H" and self.new_time is None:
            raise ValueError("new_time is required for DELAY_5H")
        return self

    def is_delayed_flight(self, flight) -> bool:
        """True for the cancelled flight itself at its new time (a delay of 8h or more). flight is anything with a
        number, a direction and a scheduled time. Always False for DELAY_5H: that traveler keeps the flight."""
        return (
            self.type == "CANCELLED"
            and self.new_time is not None
            and (flight.flight_number, flight.direction, flight.scheduled_time)
            == (self.flight.flight_number, self.flight.direction, self.new_time)
        )


class JobParseError(Exception):
    """The message is not a valid job. The text has field paths and error types, never the input values."""


def parse_job(body: str) -> Job:
    try:
        return Job.model_validate_json(body)
    except ValidationError as exc:
        # exc.errors() holds the input values, so only "loc" and "type" are used here.
        problems = []
        for err in exc.errors():
            path = ".".join(str(part) for part in err["loc"]) or "(body)"
            problems.append(f"{path}: {err['type']}")
        raise JobParseError("invalid job: " + "; ".join(problems)) from None
