"""The confirmation of a refund of the RETURN flight tells the traveler whom to contact to get home (18.1b).

An outbound refund is exactly as before. Unit tests on the text, plus two through the choice (real Postgres)."""

import re
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.internal import get_now
from app.main import app
from app.messages import HOME_HELP, confirmation_text_refund
from app.webhooks import get_db
from tests.helpers import FakeAgent, add_offered_case, new_connection
from tests.test_execute_choice import alt, choose, state, use

NEW_LINE = "If you need help getting home, please contact an Issta representative."
HOTEL = {"cancelled": False, "late_arrival": False, "nights_lost": 0, "extra_nights": 0, "returned": "0"}
UTC = timezone.utc


def text(**more):
    return confirmation_text_refund(Decimal("1840.00"), Decimal("0"), **more)


def test_the_line_is_fixed_and_has_no_address_phone_or_link():
    assert HOME_HELP == NEW_LINE
    assert not re.search(r"[0-9@]|http|www", HOME_HELP)


def test_the_return_refund_text_ends_with_the_line():
    assert text(return_leg=True).splitlines()[-1] == NEW_LINE


def test_the_outbound_refund_text_has_no_such_line():
    assert NEW_LINE not in text()
    assert NEW_LINE not in text(return_leg=False)


def test_the_outbound_refund_text_is_exactly_the_old_text():
    assert text() == (
        "Your choice is confirmed.\n"
        "Your booking is cancelled. Refund: 1,840.00 NIS. Compensation with the refund: none owed."
    )


def test_the_return_text_is_the_old_text_plus_the_line_amounts_unchanged():
    assert text(return_leg=True) == text() + "\n" + NEW_LINE


def test_the_hotel_line_stays_before_the_new_line():
    lines = text(return_leg=True, hotel=HOTEL).splitlines()
    assert lines[-2] == "Hotel: no change." and lines[-1] == NEW_LINE
    assert text(hotel=HOTEL).splitlines()[-1] == "Hotel: no change."


def test_a_delayed_flight_refund_of_the_return_leg_has_the_line_too():
    out = text(delayed=True, return_leg=True)
    assert out.splitlines()[1].startswith("Your refund is recorded.") and out.endswith(NEW_LINE)


# ---------- through the choice ----------


@pytest.fixture
def api(db, database_url, test_schema):
    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_now] = lambda: datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
    yield TestClient(app)
    app.dependency_overrides.clear()


def refund_note(db, api, case):
    use(FakeAgent())
    choose(api, case, 1)
    return state(db, case)["notes"][0][1]


def test_the_stored_confirmation_of_a_return_refund_has_the_line(api, db):
    case = add_offered_case(db, alternatives=(alt("6H900", "11"),), refund=("1530.00", "0.00"),
                            cancelled_flight_number="6H555", cancelled_leg=False)
    booking_id = db.execute("SELECT booking_id FROM case_ WHERE id = %s", (case.case_id,)).fetchone()[0]
    db.execute("UPDATE segment SET leg = 'return', status = 'cancelled' WHERE booking_id = %s", (booking_id,))
    db.commit()
    note = refund_note(db, api, case)
    assert note.splitlines()[-1] == NEW_LINE and "1,530.00 NIS" in note


def test_the_stored_confirmation_of_an_outbound_refund_has_no_line(api, db):
    case = add_offered_case(db, alternatives=(alt("6H900", "11"),), refund=("1530.00", "0.00"))
    note = refund_note(db, api, case)
    assert NEW_LINE not in note and "1,530.00 NIS" in note
