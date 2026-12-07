"""PR 9.6: a halved option says it is half under section 6(b): email, offer page, chosen page, confirmation."""

from datetime import datetime, timezone
from decimal import Decimal

from app.messages import confirmation_text_alternative
from app.offers import AlternativeOffer, store_offers
from tests.test_delay_5h import BASE, api, book, values, world  # noqa: F401  (pytest fixtures)

NOTE = "(half, under section 6(b))"


def alternative(number, hold_id, **changes):
    return AlternativeOffer(
        kind="ALTERNATIVE",
        flight_number=number,
        direction="D",
        airport_code="TLV",
        scheduled_time=datetime(2026, 12, 9, 6, 0, tzinfo=timezone.utc),
        hold_id=hold_id,
        compensation_amount=Decimal("745"),
        expires_at=datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc),
        **changes,
    )


def offered(db, world):
    book(db)
    flight_id = values(db, "SELECT id FROM flight")[0]
    booking_id = values(db, "SELECT id FROM booking")[0]
    db.execute(
        "INSERT INTO disruption (flight_id, type, source, notice_at) VALUES (%s, 'CANCELLED', 'airline_webhook', now())",
        (flight_id,),
    )
    db.execute(
        "INSERT INTO case_ (booking_id, disruption_id, status) SELECT %s, id, 'OPEN' FROM disruption", (booking_id,)
    )
    db.commit()
    case_id = values(db, "SELECT id FROM case_")[0]
    offers = [alternative("789", 7, half_compensation=True), alternative("790", 8)]
    store_offers(db, case_id, offers, world.now, BASE)
    return values(db, "SELECT token FROM case_")[0]


def test_the_email_marks_only_the_halved_option(api, db, world):  # noqa: F811
    offered(db, world)

    (body,) = values(db, "SELECT body FROM notification")
    first, second = [line for line in body.split("\n") if line.startswith("- Flight")]

    assert f"Compensation: 745.00 NIS {NOTE}." in first
    assert NOTE not in second


def test_the_offer_page_marks_only_the_halved_option(api, db, world):  # noqa: F811
    token = offered(db, world)

    html = api.get(f"/offers/{token}").text

    assert html.count(NOTE) == 1
    assert html.index("Flight 789") < html.index(NOTE) < html.index("Flight 790")


def test_the_chosen_page_marks_a_halved_choice(api, db, world):  # noqa: F811
    token = offered(db, world)
    db.execute(
        "UPDATE case_ SET status = 'DONE', chosen_offer_id = (SELECT min(id) FROM offer)"
    )
    db.commit()

    assert NOTE in api.get(f"/offers/{token}").text


def test_the_confirmation_marks_a_halved_choice():
    when = datetime(2026, 12, 9, 6, 0, tzinfo=timezone.utc)

    assert NOTE in confirmation_text_alternative("789", "D", "TLV", when, Decimal("745"), half=True)
    assert NOTE not in confirmation_text_alternative("789", "D", "TLV", when, Decimal("745"))
