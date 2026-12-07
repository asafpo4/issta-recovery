"""Tests for app/offers.py: the offers of one case are stored in one transaction (real Postgres)."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.offers import (
    AlternativeOffer,
    CaseConflict,
    CaseNotFound,
    OfferExpired,
    RefundOffer,
    store_offers,
)
from app.seed import _flight_id
from app.weekly import DatedFlight
from tests.helpers import add_case, count_rows, new_connection

NOW = datetime(2026, 12, 3, 5, 0, tzinfo=timezone.utc)
BASE = "http://127.0.0.1:8000"


def alt(flight_number="6H563", hold_id=12, hours=3, compensation="0.00", expires_in_hours=2) -> AlternativeOffer:
    departure = NOW + timedelta(hours=hours)
    return AlternativeOffer(
        kind="ALTERNATIVE",
        flight_number=flight_number,
        direction="D",
        airport_code="ATH",
        scheduled_time=departure,
        hold_id=hold_id,
        compensation_amount=Decimal(compensation),
        expires_at=NOW + timedelta(hours=expires_in_hours),
    )


def refund(amount="1840.00", compensation="3060.00") -> RefundOffer:
    return RefundOffer(kind="REFUND", refund_amount=Decimal(amount), compensation_amount=Decimal(compensation))


def case_row(conn, case_id):
    return conn.execute("SELECT status, token, token_expires_at FROM case_ WHERE id = %s", (case_id,)).fetchone()


def test_alternatives_and_refund_give_offered_with_a_token(db):
    case_id = add_case(db)

    result = store_offers(db, case_id, [alt("6H563", 12, expires_in_hours=2), alt("6H565", 13, expires_in_hours=5), refund()], NOW, BASE)

    assert (result.status, result.case_status) == ("stored", "OFFERED")
    status, token, token_expires = case_row(db, case_id)
    assert status == "OFFERED"
    assert token and len(token) >= 43  # token_urlsafe(32)
    assert token_expires == NOW + timedelta(days=14)  # the refund lasts 14 days from the start, not the latest hold
    rows = db.execute("SELECT kind, hold_id, expires_at FROM offer WHERE case_id = %s ORDER BY id", (case_id,)).fetchall()
    assert [r[0] for r in rows] == ["ALTERNATIVE", "ALTERNATIVE", "REFUND"]
    assert [r[1] for r in rows] == ["12", "13", None]  # hold_id is stored as text
    assert rows[2][2] == token_expires  # the refund expires with the token


def test_refund_only_gives_contact_with_a_token_for_14_days(db):
    case_id = add_case(db)

    result = store_offers(db, case_id, [refund()], NOW, BASE)

    assert result.case_status == "CONTACT"
    status, token, token_expires = case_row(db, case_id)
    assert status == "CONTACT" and token is not None
    assert token_expires == NOW + timedelta(days=14)
    kind, flight_id, expires_at = db.execute("SELECT kind, flight_id, expires_at FROM offer WHERE case_id = %s", (case_id,)).fetchone()
    assert (kind, flight_id, expires_at) == ("REFUND", None, token_expires)


def test_an_empty_list_gives_contact_with_no_token_and_no_offers(db):
    case_id = add_case(db)

    result = store_offers(db, case_id, [], NOW, BASE)

    assert result.case_status == "CONTACT"
    assert case_row(db, case_id) == ("CONTACT", None, None)
    assert count_rows(db, "offer") == 0
    body = db.execute("SELECT body FROM notification WHERE case_id = %s", (case_id,)).fetchone()[0]
    assert "contact an Issta representative" in body and "/offers/" not in body


def test_a_contact_case_from_the_start_with_an_empty_list_gets_one_notification(db):
    case_id = add_case(db, status="CONTACT")

    result = store_offers(db, case_id, [], NOW, BASE)

    assert (result.status, result.case_status) == ("stored", "CONTACT")
    assert count_rows(db, "notification") == 1
    assert case_row(db, case_id) == ("CONTACT", None, None)


def test_one_email_notification_with_the_link(db):
    case_id = add_case(db)

    store_offers(db, case_id, [alt(), refund()], NOW, BASE + "/")  # a trailing slash does not double

    token = case_row(db, case_id)[1]
    channel, body = db.execute("SELECT channel, body FROM notification WHERE case_id = %s", (case_id,)).fetchone()
    assert channel == "email"
    assert f"Choose here: {BASE}/offers/{token}" in body


def test_a_second_call_is_a_duplicate_and_changes_nothing(db):
    case_id = add_case(db)
    store_offers(db, case_id, [alt(), refund()], NOW, BASE)
    before = (case_row(db, case_id), count_rows(db, "offer"), count_rows(db, "notification"), count_rows(db, "flight"))

    again = store_offers(db, case_id, [alt("6H999", 99), refund("1.00", "2.00")], NOW + timedelta(hours=1), BASE)

    assert again.status == "duplicate"
    assert (case_row(db, case_id), count_rows(db, "offer"), count_rows(db, "notification"), count_rows(db, "flight")) == before


def test_a_duplicate_is_still_a_duplicate_after_the_offers_expired(db):
    case_id = add_case(db)
    store_offers(db, case_id, [alt(), refund()], NOW, BASE)

    again = store_offers(db, case_id, [alt()], NOW + timedelta(days=3), BASE)

    assert again.status == "duplicate"


def test_a_missing_flight_is_inserted_without_seeded_at(db):
    case_id = add_case(db)
    flights_before = count_rows(db, "flight")

    store_offers(db, case_id, [alt("6H563")], NOW, BASE)

    assert count_rows(db, "flight") == flights_before + 1
    number, direction, airport, seeded_at = db.execute(
        "SELECT flight_number, direction, airport_code, seeded_at FROM flight WHERE flight_number = '6H563'"
    ).fetchone()
    assert (number, direction, airport, seeded_at) == ("6H563", "D", "ATH", None)
    offer_flight = db.execute("SELECT f.flight_number FROM offer o JOIN flight f ON f.id = o.flight_id").fetchone()[0]
    assert offer_flight == "6H563"


def test_an_existing_flight_is_reused(db):
    case_id = add_case(db)
    other_case = add_case(db, flight_number="6H777")
    store_offers(db, case_id, [alt("6H563", 12)], NOW, BASE)
    flights = count_rows(db, "flight")

    store_offers(db, other_case, [alt("6H563", 14)], NOW, BASE)

    assert count_rows(db, "flight") == flights
    assert db.execute("SELECT count(DISTINCT flight_id) FROM offer").fetchone()[0] == 1


def test_the_seed_finds_a_flight_row_made_by_the_offers_and_leaves_seeded_at_empty(db):
    case_id = add_case(db)
    store_offers(db, case_id, [alt("6H563")], NOW, BASE)
    stored_id = db.execute("SELECT id FROM flight WHERE flight_number = '6H563'").fetchone()[0]

    same_id = _flight_id(db, DatedFlight("6H563", "D", "ATH", NOW + timedelta(hours=3)))

    assert same_id == stored_id
    assert db.execute("SELECT seeded_at FROM flight WHERE id = %s", (stored_id,)).fetchone()[0] is None


def test_money_is_stored_exactly(db):
    case_id = add_case(db)

    store_offers(db, case_id, [alt(compensation="0.10"), refund("1840.05", "3060.10")], NOW, BASE)

    rows = db.execute("SELECT kind, refund_amount, compensation_amount FROM offer ORDER BY id").fetchall()
    assert rows == [("ALTERNATIVE", None, Decimal("0.10")), ("REFUND", Decimal("1840.05"), Decimal("3060.10"))]


def test_a_contact_case_from_the_start_refuses_offers_and_writes_nothing(db):
    case_id = add_case(db, status="CONTACT")

    with pytest.raises(CaseConflict):
        store_offers(db, case_id, [alt(), refund()], NOW, BASE)

    assert count_rows(db, "offer") == 0 and count_rows(db, "notification") == 0
    assert case_row(db, case_id) == ("CONTACT", None, None)


@pytest.mark.parametrize("status", ["CHOSEN", "DONE", "OFFERED"])
def test_a_case_that_is_past_open_refuses_offers(db, status):
    case_id = add_case(db, status=status)

    with pytest.raises(CaseConflict):
        store_offers(db, case_id, [alt()], NOW, BASE)

    assert count_rows(db, "offer") == 0 and count_rows(db, "notification") == 0


def test_an_unknown_case_raises_case_not_found(db):
    with pytest.raises(CaseNotFound):
        store_offers(db, 999999, [], NOW, BASE)


def test_an_alternative_that_expires_now_or_earlier_is_refused_and_nothing_is_written(db):
    case_id = add_case(db)
    flights = count_rows(db, "flight")

    with pytest.raises(OfferExpired):
        store_offers(db, case_id, [alt(expires_in_hours=0), refund()], NOW, BASE)

    assert count_rows(db, "offer") == 0 and count_rows(db, "notification") == 0
    assert count_rows(db, "flight") == flights
    assert case_row(db, case_id) == ("OPEN", None, None)


def test_two_calls_at_the_same_moment_store_once(db, database_url, test_schema):
    case_id = add_case(db)
    barrier = threading.Barrier(2)

    def run(_):
        with new_connection(database_url, test_schema) as conn:
            barrier.wait()
            return store_offers(conn, case_id, [alt(), refund()], NOW, BASE).status

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(run, range(2)))

    assert results == ["duplicate", "stored"]
    assert count_rows(db, "notification") == 1
    assert count_rows(db, "offer") == 2
