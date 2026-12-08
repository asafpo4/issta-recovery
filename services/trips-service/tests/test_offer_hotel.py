"""The hotel sentence of each offer: stored with the offer, shown to the traveler without Issta's cost."""

from datetime import datetime, timedelta, timezone

import pytest

from app.demo import load_demo
from app.messages import hotel_line
from app.offers import AlternativeOffer, OffersBody, RefundOffer, store_offers
from app.pages import build_page, render_page
from tests.helpers import add_case, new_connection

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)
WHEN = NOW + timedelta(days=15)


def change(*, late=False, cancelled=False, lost=0, extra=0, returned="0.00", cost="777.00"):
    return {"check_in": "2026-12-22", "check_out": "2026-12-27", "late_arrival": late, "cancelled": cancelled,
            "nights_lost": lost, "extra_nights": extra, "returned": returned, "cost": cost}


@pytest.mark.parametrize(
    "hotel, sentence",
    [
        (change(late=True), "Hotel: we will tell the hotel that you arrive late."),
        (change(late=True, lost=1, returned="600.00"),
         "Hotel: we will tell the hotel that you arrive late. You get back 600.00 NIS for 1 night you will not use."),
        (change(late=True, lost=2, returned="1200.00"),
         "Hotel: we will tell the hotel that you arrive late. You get back 1,200.00 NIS for 2 nights you will not use."),
        (change(extra=1), "Hotel: 1 extra night is added, at no cost to you."),
        (change(extra=2), "Hotel: 2 extra nights are added, at no cost to you."),
        (change(lost=1, returned="600.00"), "Hotel: your stay ends 1 night earlier. You get back 600.00 NIS."),
        (change(cancelled=True, lost=5, returned="3000.00"), "Hotel: cancelled. You get back 3,000.00 NIS."),
        (change(), "Hotel: no change."),
        (None, ""),
    ],
)
def test_sentence(hotel, sentence):
    assert hotel_line(hotel) == sentence


def alternative(hotel=None, number="9002", hold_id=1):
    return {"kind": "ALTERNATIVE", "flight_number": number, "direction": "D", "airport_code": "WAW",
            "scheduled_time": WHEN.isoformat(), "hold_id": hold_id, "compensation_amount": "0.00",
            "expires_at": (NOW + timedelta(hours=24)).isoformat(), **({"hotel": hotel} if hotel else {})}


def refund(hotel=None):
    return {"kind": "REFUND", "refund_amount": "1840.00", "compensation_amount": "0.00",
            **({"hotel": hotel} if hotel else {})}


LOST = change(late=True, lost=1, returned="600.00")
CANCELLED = change(cancelled=True, lost=5, returned="3000.00")


def store(db, *offers):
    case_id = add_case(db)
    body = OffersBody.model_validate({"offers": list(offers)})
    store_offers(db, case_id, body.offers, NOW, "http://127.0.0.1:8000")
    token = db.execute("SELECT token FROM case_ WHERE id = %s", (case_id,)).fetchone()[0]
    text = db.execute("SELECT body FROM notification WHERE case_id = %s", (case_id,)).fetchone()[0]
    db.rollback()
    return case_id, token, text


def page(database_url, test_schema, token):
    with new_connection(database_url, test_schema) as conn:
        return render_page(build_page(conn, token, NOW)).body.decode()


def test_the_message_and_the_page_have_one_sentence_per_offer_and_never_the_cost(db, database_url, test_schema):
    _, token, text = store(db, alternative(LOST), refund(CANCELLED))

    html = page(database_url, test_schema, token)

    for shown in (text, html):
        assert shown.count("Hotel:") == 2
        assert hotel_line(LOST) in shown and hotel_line(CANCELLED) in shown
        assert "777.00" not in shown


def test_offers_without_a_hotel_show_no_hotel_line(db, database_url, test_schema):
    _, token, text = store(db, alternative(), refund())

    assert "Hotel" not in text
    assert "Hotel" not in page(database_url, test_schema, token)


def test_the_page_after_the_choice_keeps_the_sentence(db, database_url, test_schema):
    case_id, token, _ = store(db, alternative(LOST), refund(CANCELLED))
    db.execute(
        "UPDATE case_ SET status = 'CHOSEN', chosen_at = %s, chosen_offer_id = "
        "(SELECT id FROM offer WHERE case_id = %s AND kind = 'REFUND') WHERE id = %s",
        (NOW, case_id, case_id),
    )
    db.commit()

    html = page(database_url, test_schema, token)

    assert hotel_line(CANCELLED) in html and "777.00" not in html


def test_the_demo_page_shows_the_cost_to_issta(db):
    store(db, alternative(LOST), refund(CANCELLED))

    (case,) = load_demo(db, NOW)["cases"]

    assert all(offer.endswith("hotel cost to Issta 777.00 NIS") for offer in case["offers"])


@pytest.mark.parametrize("bad", [{**LOST, "extra": 1}, {**LOST, "nights_lost": -1}, {**LOST, "cost": 600}])
def test_a_bad_hotel_is_refused(bad):
    with pytest.raises(ValueError):
        OffersBody.model_validate({"offers": [refund(bad)]})
