"""Tests for GET /offers/{token}: the read-only offer page, and the log filter that hides the token."""

import logging
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.internal import get_now
from app.main import app
from app.pages import HideOfferToken, build_page
from app.webhooks import get_db
from tests.helpers import add_offered_case, new_connection, running_server, without_logo

UTC = timezone.utc
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
LATER = datetime(2099, 1, 1, tzinfo=UTC)
TABLES = ["flight", "booking", "segment", "disruption", "case_", "offer", "notification"]
HEADERS = {
    "cache-control": "no-store",
    "referrer-policy": "no-referrer",
    "x-content-type-options": "nosniff",
    "x-robots-tag": "noindex",
}
CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; form-action 'self'; frame-ancestors 'none'"


@pytest.fixture
def api(db, database_url, test_schema):
    # Every request gets its own connection on the test schema. The clock is fixed at NOW.
    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_now] = lambda: NOW
    yield TestClient(app)
    app.dependency_overrides.clear()


def alt(flight_number="6H900", when=datetime(2026, 12, 8, 13, 30, tzinfo=UTC), expires=LATER, comp="1530.00", **more):
    return {"flight_number": flight_number, "scheduled_time": when, "expires_at": expires, "compensation": comp, **more}


def two_alternatives_and_refund(db, **more):
    return add_offered_case(
        db,
        alternatives=(alt("6H900", comp="0.00"), alt("6H901", when=datetime(2026, 12, 9, 7, 5, tzinfo=UTC))),
        refund=("3060.00", "1530.00"),
        **more,
    )


def check_page_headers(response):
    assert response.headers["content-type"].startswith("text/html")
    for name, value in HEADERS.items():
        assert response.headers[name] == value
    assert response.headers["content-security-policy"] == CSP


# ---------- unknown and bad tokens: 404, no token in the page ----------


def test_unknown_token_is_404_html_without_the_token(api, db):
    token = "A" * 43
    response = api.get(f"/offers/{token}")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert token not in response.text


@pytest.mark.parametrize("token", ["abc", "a" * 44, "a" * 42 + "!", "a" * 42 + ".", "a" * 42 + "é"])
def test_a_token_with_the_wrong_shape_is_404_html_without_the_token(api, db, token):
    response = without_logo(api.get(f"/offers/{token}"))
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert token not in response.text


def test_an_open_case_with_a_token_has_no_page(api, db):
    case = add_offered_case(db, status="OPEN", refund=("920.00", "0.00"))
    assert api.get(f"/offers/{case.token}").status_code == 404


# ---------- expiry: only for OFFERED and CONTACT ----------


@pytest.mark.parametrize("status, kwargs", [("OFFERED", {"alternatives": (alt(),)}), ("CONTACT", {})])
@pytest.mark.parametrize("delta", [timedelta(0), timedelta(seconds=-1), timedelta(days=-3)])
def test_an_expired_token_is_410(api, db, status, kwargs, delta):
    case = add_offered_case(db, status=status, token_expires_at=NOW + delta, refund=("920.00", "0.00"), **kwargs)
    response = api.get(f"/offers/{case.token}")
    assert response.status_code == 410
    assert "expired" in response.text
    assert case.token not in response.text
    check_page_headers(response)


def test_a_token_one_second_before_expiry_still_works(api, db):
    case = add_offered_case(db, token_expires_at=NOW + timedelta(seconds=1), alternatives=(alt(),))
    assert api.get(f"/offers/{case.token}").status_code == 200


# ---------- case statuses ----------


def test_offered_case_shows_the_offers_page(api, db):
    case = two_alternatives_and_refund(db)
    response = api.get(f"/offers/{case.token}")
    assert response.status_code == 200
    check_page_headers(response)
    assert "6H900" in response.text and "6H901" in response.text


def test_contact_case_with_a_token_shows_only_the_refund(api, db):
    case = add_offered_case(db, status="CONTACT", refund=("2760.00", "0.00"))
    response = api.get(f"/offers/{case.token}")
    assert response.status_code == 200
    assert "2,760.00 NIS" in response.text
    assert "Flight " not in response.text  # no alternative is listed


@pytest.mark.parametrize("status, word", [("CHOSEN", "finishing"), ("DONE", "confirmed")])
def test_chosen_and_done_cases_show_the_chosen_alternative(api, db, status, word):
    case = two_alternatives_and_refund(db, status=status, chosen=1)
    response = api.get(f"/offers/{case.token}")
    assert response.status_code == 200
    assert word in response.text
    assert "6H901" in response.text and "6H900" not in response.text  # only what was chosen
    check_page_headers(response)


@pytest.mark.parametrize("status", ["CHOSEN", "DONE"])
def test_chosen_and_done_cases_show_the_chosen_refund(api, db, status):
    case = two_alternatives_and_refund(db, status=status, chosen=2)
    response = api.get(f"/offers/{case.token}")
    assert response.status_code == 200
    assert "3,060.00 NIS" in response.text and "1,530.00 NIS" in response.text
    assert "6H901" not in response.text


@pytest.mark.parametrize("status", ["CHOSEN", "DONE"])
def test_chosen_and_done_pages_work_after_the_token_expired_and_for_an_inactive_booking(api, db, status):
    case = two_alternatives_and_refund(
        db, status=status, chosen=0, token_expires_at=NOW - timedelta(days=2), booking_status="CANCELLED"
    )
    assert api.get(f"/offers/{case.token}").status_code == 200


def test_a_booking_that_is_not_active_is_410(api, db):
    case = two_alternatives_and_refund(db, booking_status="CANCELLED")
    response = api.get(f"/offers/{case.token}")
    assert response.status_code == 410
    assert "no longer available" in response.text
    assert case.token not in response.text
    check_page_headers(response)


# ---------- the content ----------


def test_the_page_shows_exact_amounts_israel_time_and_hold_times(api, db):
    case = add_offered_case(
        db,
        alternatives=(
            alt("6H900", when=datetime(2026, 12, 8, 13, 30, tzinfo=UTC), expires=datetime(2026, 12, 6, 10, 15, tzinfo=UTC), comp="3060.00"),
        ),
        refund=("1380.00", "3060.00"),
    )
    text = api.get(f"/offers/{case.token}").text
    assert "Flight 6H900" in text
    assert "Ben Gurion to ATH" in text
    assert "2026-12-08 15:30" in text  # 13:30 UTC is 15:30 in winter
    assert "3,060.00 NIS" in text
    assert "Held until 2026-12-06 12:15" in text
    assert "1,380.00 NIS" in text  # the refund


def test_a_summer_flight_uses_summer_time(api, db):
    case = add_offered_case(
        db, alternatives=(alt("6H900", when=datetime(2026, 7, 8, 12, 0, tzinfo=UTC)),), token_expires_at=LATER
    )
    assert "2026-07-08 15:00" in api.get(f"/offers/{case.token}").text


def test_a_compensation_of_zero_reads_none_owed(api, db):
    case = add_offered_case(db, alternatives=(alt(comp="0.00"),), refund=("1234.56", "0.00"))
    text = api.get(f"/offers/{case.token}").text
    assert "none owed" in text
    assert "0.00" not in text


def test_an_alternative_whose_hold_ended_is_shown_as_no_longer_held(api, db):
    case = add_offered_case(
        db,
        alternatives=(alt("6H900", expires=NOW - timedelta(minutes=1)), alt("6H901", when=datetime(2026, 12, 9, 7, 5, tzinfo=UTC))),
        token_expires_at=NOW + timedelta(hours=5),
    )
    text = api.get(f"/offers/{case.token}").text
    assert text.count("no longer held") == 1
    assert "6H900" in text and "6H901" in text


def test_the_page_has_no_traveler_name_or_email(api, db):
    case = two_alternatives_and_refund(db)
    text = api.get(f"/offers/{case.token}").text
    assert "Test Traveler" not in text and "traveler@example.com" not in text


def test_html_in_a_flight_number_is_escaped(api, db):
    case = add_offered_case(db, alternatives=(alt("<script>alert(1)</script>"),))
    text = api.get(f"/offers/{case.token}").text
    assert "<script>" not in text
    assert "&lt;script&gt;" in text


# ---------- GET changes nothing ----------


def snapshot(conn):
    return {t: conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in TABLES}


@pytest.mark.parametrize("status", ["OFFERED", "CHOSEN", "DONE"])
def test_get_leaves_every_row_unchanged(api, db, status):
    case = two_alternatives_and_refund(db, status=status, chosen=0 if status != "OFFERED" else None)
    before = snapshot(db)
    db.rollback()
    for _ in range(2):
        api.get(f"/offers/{case.token}")
        api.get("/offers/" + "z" * 43)
    db.rollback()
    assert snapshot(db) == before


def test_the_page_connection_is_read_only(db, database_url, test_schema):
    case = two_alternatives_and_refund(db)
    with new_connection(database_url, test_schema) as conn:
        assert build_page(conn, case.token, NOW).status == 200
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            conn.execute("UPDATE case_ SET status = 'DONE'")


# ---------- the token stays out of the logs ----------


def access_record(path):
    # The same shape uvicorn gives its access log: client, method, path, http version, status.
    return logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", path, "1.1", 200), None,
    )


def test_the_filter_hides_the_token_in_an_access_record():
    token = "Ab-_" * 10 + "xyz"
    record = access_record(f"/offers/{token}")
    assert HideOfferToken().filter(record) is True
    line = record.getMessage()
    assert token not in line
    assert '"GET /offers/<hidden> HTTP/1.1" 200' in line


def test_the_filter_keeps_other_paths_and_the_query_out_of_the_token():
    record = access_record("/health")
    HideOfferToken().filter(record)
    assert record.getMessage().endswith('"GET /health HTTP/1.1" 200')
    record = access_record("/offers/abc?x=1")
    HideOfferToken().filter(record)
    assert "abc" not in record.getMessage() and "?x=1" in record.getMessage()


def test_a_real_uvicorn_server_does_not_log_the_token(db, database_url, test_schema):
    case = two_alternatives_and_refund(db)
    unknown = "Q" * 43

    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_now] = lambda: NOW
    try:
        with running_server(app) as (port, lines):
            for token in (case.token, unknown):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/offers/{token}", timeout=5).read()
                except urllib.error.HTTPError:
                    pass
    finally:
        app.dependency_overrides.clear()
    offers_lines = [line for line in lines if "/offers/" in line]
    assert len(offers_lines) == 2  # both requests were logged ...
    assert all(case.token not in line and unknown not in line for line in lines)  # ... without the token
    assert all("/offers/<hidden>" in line for line in offers_lines)


# ---------- the CHOSEN and DONE pages (5.4) ----------


def test_done_alternative_page_says_the_seats_are_confirmed(api, db):
    case = two_alternatives_and_refund(db, status="DONE", chosen=1)
    text = api.get(f"/offers/{case.token}").text
    assert "Your choice is confirmed" in text and "Your seats are confirmed" in text
    assert "Finish now" not in text and "not finished it yet" not in text


def test_done_refund_page_says_the_booking_is_cancelled(api, db):
    case = two_alternatives_and_refund(db, status="DONE", chosen=2)
    text = api.get(f"/offers/{case.token}").text
    assert "Your choice is confirmed" in text and "Your booking is cancelled" in text
    assert "Your seats are confirmed" not in text and "Finish now" not in text


@pytest.mark.parametrize("chosen", [1, 2])
def test_chosen_page_says_it_is_not_finished_and_offers_the_button(api, db, chosen):
    case = two_alternatives_and_refund(db, status="CHOSEN", chosen=chosen)
    text = api.get(f"/offers/{case.token}").text
    assert "We recorded your choice" in text
    assert "have not finished it yet" in text and "still finishing" in text
    assert "safe to press" in text and "Finish now" in text
    assert "Your choice is confirmed" not in text


# ---------- the explanation (step 7.6) ----------

RIGHTS = "About your rights\nYou may choose a refund or a replacement flight (section 6(a)(2))."


def set_explanation(db, case_id, text):
    db.execute("UPDATE case_ SET explanation = %s WHERE id = %s", (text, case_id))
    db.commit()


def test_the_page_shows_the_explanation_under_the_offers(api, db):
    case = two_alternatives_and_refund(db)
    set_explanation(db, case.case_id, RIGHTS)

    response = api.get(f"/offers/{case.token}")

    assert response.status_code == 200
    assert "About your rights\nYou may choose a refund or a replacement flight (section 6(a)(2))." in response.text
    assert response.text.index("Choose the refund") < response.text.index("About your rights")
    assert "white-space: pre-line" in response.text  # the line break is kept by CSS, not by |safe
    check_page_headers(response)  # the same headers and the same CSP as before


def test_html_in_the_explanation_is_escaped(api, db):
    case = two_alternatives_and_refund(db)
    set_explanation(db, case.case_id, "About your rights\n<script>alert(1)</script> & <b>bold</b>")

    text = api.get(f"/offers/{case.token}").text

    assert "<script>alert" not in text and "<b>bold" not in text
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; &lt;b&gt;bold&lt;/b&gt;" in text


def test_a_case_without_an_explanation_shows_the_page_as_before(api, db):
    case = two_alternatives_and_refund(db)

    text = api.get(f"/offers/{case.token}").text

    assert "About your rights" not in text and "pre-line" not in text and "rights" not in text.lower()


def test_a_refund_only_case_shows_the_explanation_too(api, db):
    case = add_offered_case(db, status="CONTACT", refund=("920.00", "0.00"))
    set_explanation(db, case.case_id, RIGHTS)

    assert "About your rights" in api.get(f"/offers/{case.token}").text
