"""The offers of one case: the body models and the one transaction that stores them.

agent-service posts the offers of a case once it has planned and held the seats (step 4.8). This file
only stores what it is given. It decides the case status, the token and the notification, never the money.
"""

import secrets
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal

import psycopg
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator

from app.feed import CANCELLED, DELAY_5H
from app.messages import notification_text, with_hebrew_link

MAX_EXPLANATION_CHARS = 1500
# How long a refund stays selectable when no alternative is held (a cancellation). For a delay it is until the
# new departure time.
REFUND_LIFETIME = timedelta(days=14)


def _money_from_text(value):
    # Money is text in JSON ("1840.00"). A JSON number would already have gone through a float.
    # A Decimal is allowed so that Python code (the tests) can build a model directly.
    if isinstance(value, str):
        try:
            value = Decimal(value)
        except ArithmeticError:
            raise ValueError("money is not a number") from None
    if not isinstance(value, Decimal):
        raise ValueError("money must be text")
    # NaN and Infinity are refused here: the error text of a later check would carry them into the JSON answer.
    if not value.is_finite():
        raise ValueError("money must be a finite number")
    return value


# ge 0, at most 2 decimals, at most 10 digits: the same as the numeric(10,2) columns. NaN is refused.
Money = Annotated[Decimal, BeforeValidator(_money_from_text), Field(ge=0, max_digits=10, decimal_places=2)]


def _must_be_utc(value: datetime) -> datetime:
    # One moment, one spelling: a time with another offset is refused, not converted.
    if value.utcoffset() != timedelta(0):
        raise ValueError("must be in UTC (ends with Z)")
    return value


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class HotelChange(_Strict):
    """What an offer does to the hotel. check_in to cancelled is the wanted reservation."""

    check_in: date
    check_out: date
    late_arrival: bool = Field(strict=True)
    cancelled: bool = Field(strict=True)
    nights_lost: int = Field(strict=True, ge=0)
    extra_nights: int = Field(strict=True, ge=0)
    returned: Money  # to the traveler
    cost: Money  # to Issta: shown on the demo page only


def _jsonb(hotel: HotelChange | None) -> Jsonb | None:
    return None if hotel is None else Jsonb(hotel.model_dump(mode="json"))


class AlternativeOffer(_Strict):
    kind: Literal["ALTERNATIVE"]
    flight_number: str = Field(min_length=1)
    direction: Literal["D", "A"]
    airport_code: str = Field(min_length=1)
    scheduled_time: AwareDatetime
    hold_id: int = Field(strict=True, ge=1)  # the id of the hold in suppliers-sim
    compensation_amount: Money
    expires_at: AwareDatetime
    half_compensation: bool = Field(False, strict=True)  # section 6(b)
    hotel: HotelChange | None = None

    _utc = field_validator("scheduled_time", "expires_at")(_must_be_utc)


class RefundOffer(_Strict):
    kind: Literal["REFUND"]
    refund_amount: Money
    compensation_amount: Money  # no expires_at: trips-service sets it to the token expiry
    hotel: HotelChange | None = None


Offer = Annotated[AlternativeOffer | RefundOffer, Field(discriminator="kind")]


class OffersBody(_Strict):
    offers: list[Offer]
    # The rights text (step 7.6), written by agent-service. It is plain text for people: a heading line and a paragraph.
    explanation: str | None = Field(None, min_length=1, max_length=MAX_EXPLANATION_CHARS)

    @field_validator("explanation")
    @classmethod
    def explanation_is_plain_ascii_text(cls, value: str | None) -> str | None:
        # Printable ASCII and newline only: no markup (< >), no other control character, no other alphabet.
        # The page escapes it anyway; this keeps it out of the database and the notification too.
        if value is not None and (any(not (" " <= c <= "~" or c == "\n") for c in value) or "<" in value or ">" in value):
            raise ValueError("must be plain ASCII text without < or >")
        return value

    @model_validator(mode="after")
    def check_the_list(self):
        alternatives = [o for o in self.offers if isinstance(o, AlternativeOffer)]
        refunds = [o for o in self.offers if isinstance(o, RefundOffer)]
        if len(alternatives) > 2:
            raise ValueError("at most 2 alternatives")
        if len(refunds) > 1:
            raise ValueError("at most 1 refund")
        flights = {(o.flight_number, o.direction, o.scheduled_time) for o in alternatives}
        if len(flights) != len(alternatives):
            raise ValueError("the alternatives must be on different flights")
        if self.explanation is not None and not self.offers:
            raise ValueError("an explanation needs at least one offer")
        return self


class CaseNotFound(Exception):
    pass


class CaseConflict(Exception):
    """The case cannot take offers now (its status is past OPEN, or it is a contact-only case)."""


class OfferExpired(Exception):
    """An alternative expires at or before now."""


class StoreResult(BaseModel):
    status: Literal["stored", "duplicate"]
    case_status: str | None = None  # only when stored


def _flight_id(conn: psycopg.Connection, offer: AlternativeOffer) -> int:
    # The flight may have no bookings, so trips-service may not know it yet. Insert it if it is missing
    # (seeded_at stays NULL), then read its id. The same two statements as the seed.
    conn.execute(
        """
        INSERT INTO flight (flight_number, direction, airport_code, scheduled_time)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (flight_number, direction, scheduled_time) DO NOTHING
        """,
        (offer.flight_number, offer.direction, offer.airport_code, offer.scheduled_time),
    )
    return conn.execute(
        "SELECT id FROM flight WHERE flight_number = %s AND direction = %s AND scheduled_time = %s",
        (offer.flight_number, offer.direction, offer.scheduled_time),
    ).fetchone()[0]


def _store(
    conn: psycopg.Connection, case_id: int, offers: list, now: datetime, base_url: str, explanation: str | None
) -> StoreResult:
    # 1. The case row is locked until the end: a second call for the same case waits here, then sees the notification.
    row = conn.execute("SELECT status FROM case_ WHERE id = %s FOR UPDATE", (case_id,)).fetchone()
    if row is None:
        raise CaseNotFound()
    status = row[0]
    # An OPEN case may have a notice from before (a replaced delay of 2h): it is not "already answered".
    # INFORMED is not in this check, so it reaches the CaseConflict test below.
    if status not in ("OPEN", "INFORMED") and conn.execute(
        "SELECT 1 FROM notification WHERE case_id = %s", (case_id,)
    ).fetchone():
        return StoreResult(status="duplicate")  # a queue redelivery: change nothing, even if the offers expired

    # 2. Who may get offers.
    if status not in ("OPEN", "CONTACT") or (status == "CONTACT" and offers):
        raise CaseConflict()
    alternatives = [o for o in offers if isinstance(o, AlternativeOffer)]
    refund = next((o for o in offers if isinstance(o, RefundOffer)), None)
    if any(o.expires_at <= now for o in alternatives):
        raise OfferExpired()

    # A delayed flight: trips-service writes the text itself (fixed rights), so no explanation from the agent is kept.
    disruption_type, scheduled_time, *delayed = conn.execute(
        """
        SELECT d.type, f.scheduled_time, f.flight_number, f.direction, f.airport_code, d.new_time
        FROM case_ c JOIN disruption d ON d.id = c.disruption_id JOIN flight f ON f.id = d.flight_id
        WHERE c.id = %s
        """,
        (case_id,),
    ).fetchone()
    # A delay of 8h or more: is the flight itself, at its new time, one of the offers?
    number, direction, _, new_time = delayed
    own_flight = own_delay = None
    if disruption_type == CANCELLED and new_time is not None:
        own_flight = next(
            (o for o in alternatives if (o.flight_number, o.direction, o.scheduled_time) == (number, direction, new_time)),
            None,
        )
        own_delay = new_time - scheduled_time
    delayed = tuple(delayed) if disruption_type == DELAY_5H else None
    if delayed:
        explanation = None

    # 3. The token: only for a case with offers. It lives as long as the longest hold.
    token = token_expires_at = None
    # The link lives as long as the refund, which is promised from the start: the new departure time of a delay,
    # 14 days otherwise. Alternatives still end at their own time (pages.py answers 409 for them).
    if refund:
        token, token_expires_at = secrets.token_urlsafe(32), delayed[3] if delayed else now + REFUND_LIFETIME
    elif alternatives:
        token, token_expires_at = secrets.token_urlsafe(32), max(o.expires_at for o in alternatives)
    new_status = "OFFERED" if alternatives else "CONTACT"
    if not offers:
        explanation = None  # no offers: the traveler is asked to contact a representative and there is no rights block

    # 4. The writes.
    for offer in alternatives:
        conn.execute(
            """
            INSERT INTO offer (case_id, kind, flight_id, hold_id, compensation_amount, expires_at, half_compensation,
                               hotel)
            VALUES (%s, 'ALTERNATIVE', %s, %s, %s, %s, %s, %s)
            """,
            (case_id, _flight_id(conn, offer), str(offer.hold_id), offer.compensation_amount, offer.expires_at,
             offer.half_compensation, _jsonb(offer.hotel)),
        )
    if refund:
        conn.execute(
            """
            INSERT INTO offer (case_id, kind, refund_amount, compensation_amount, expires_at, hotel)
            VALUES (%s, 'REFUND', %s, %s, %s, %s)
            """,
            (case_id, refund.refund_amount, refund.compensation_amount, token_expires_at, _jsonb(refund.hotel)),
        )
    conn.execute(
        "UPDATE case_ SET status = %s, token = %s, token_expires_at = %s, explanation = %s WHERE id = %s",
        (new_status, token, token_expires_at, explanation, case_id),
    )
    link = f"{base_url.rstrip('/')}/offers/{token}" if token else None
    conn.execute(
        "INSERT INTO notification (case_id, channel, body) VALUES (%s, 'email', %s)",
        (case_id, with_hebrew_link(notification_text(alternatives, refund, link, explanation, delayed, own_flight, own_delay), link)),
    )
    return StoreResult(status="stored", case_status=new_status)


def store_offers(
    conn: psycopg.Connection, case_id: int, offers: list, now: datetime, base_url: str, explanation: str | None = None
) -> StoreResult:
    """Store the offers of one case, and its explanation, in ONE transaction. Raises CaseNotFound, CaseConflict or OfferExpired.

    "stored" is committed. "duplicate" and every error roll back, so the lock is released and nothing is written.
    The caller must pass a connection with no open transaction.
    """
    try:
        result = _store(conn, case_id, offers, now, base_url, explanation)
    except BaseException:
        conn.rollback()
        raise
    if result.status == "stored":
        conn.commit()
    else:
        conn.rollback()
    return result
