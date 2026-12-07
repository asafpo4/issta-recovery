"""A choice changes the hotel (step 17.5): what is sent to agent-service, what is stored, what the traveler gets."""

import json
from datetime import date, datetime, timedelta, timezone

import httpx2
import pytest
from psycopg.types.json import Jsonb

from app.choice import finish_choice
from app.demo import load_demo
from app.messages import expired_text, failed_choice_text, failed_delay_choice_text, hotel_line, expired_delay_text
from app.pages import build_page, render_page
from app.timers import retry_choices
from tests.helpers import add_offered_case, new_connection

NOW = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
LATER = NOW + timedelta(minutes=5)
KEY = "test-internal-key-0123456789"


def change(**kwargs):
    base = {"check_in": "2026-12-23", "check_out": "2026-12-27", "late_arrival": True, "cancelled": False,
            "nights_lost": 1, "extra_nights": 0, "returned": "600.00", "cost": "600.00"}
    return {**base, **kwargs}


MOVE = change()
CANCEL = change(check_in="2026-12-22", late_arrival=False, cancelled=True, nights_lost=5, returned="3000.00")


def chosen_case(db, index, *, hotel=True, alternatives=1):
    """A CHOSEN case with `alternatives` held flights and a refund (the last offer). index = the chosen one."""
    alts = tuple(
        {"flight_number": f"900{i}", "scheduled_time": NOW + timedelta(days=15, hours=i),
         "expires_at": NOW + timedelta(hours=20), "compensation": "0.00", "hold_id": str(11 + i)}
        for i in range(alternatives)
    )
    case = add_offered_case(db, alternatives=alts, refund=("1840.00", "0.00"), chosen=index,
                            token_expires_at=NOW + timedelta(days=14))
    booking_id = db.execute("SELECT booking_id FROM case_ WHERE id = %s", (case.case_id,)).fetchone()[0]
    db.execute("UPDATE case_ SET status = 'CHOSEN' WHERE id = %s", (case.case_id,))
    if hotel:
        db.execute(
            "INSERT INTO hotel_stay (booking_id, check_in, check_out, nightly_price, price_paid, free_cancel_until) "
            "VALUES (%s, '2026-12-22', '2026-12-27', 600, 3000, '2025-12-22')",
            (booking_id,),
        )
        for offer_id, target in zip(case.offer_ids, [MOVE] * alternatives + [CANCEL]):
            db.execute("UPDATE offer SET hotel = %s WHERE id = %s", (Jsonb(target), offer_id))
    db.commit()
    return case, booking_id


class Agent:
    def __init__(self, *answers):
        self.answers = list(answers) or [ok]
        self.bodies = []
        self.client = httpx2.Client(base_url="http://127.0.0.1:8002", transport=httpx2.MockTransport(self.handle))

    def handle(self, request):
        self.bodies.append(json.loads(request.content))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return answer(request)


def ok(request):
    return httpx2.Response(200, json={"status": "done"})


def hotel_failed(request):
    confirmed = json.loads(request.content)["confirm_hold_id"]
    return httpx2.Response(502, json={"error": {"details": {
        "confirmed": confirmed, "released": [], "failed_releases": 0, "hotel_failed": True}}})


def release_failed(request):
    confirmed = json.loads(request.content)["confirm_hold_id"]
    return httpx2.Response(502, json={"error": {"details": {
        "confirmed": confirmed, "released": [], "failed_releases": 1}}})


def down(request):
    return httpx2.Response(502, json={"error": {"details": {}}})


def state(db, case, booking_id):
    status = db.execute("SELECT status FROM case_ WHERE id = %s", (case.case_id,)).fetchone()[0]
    stay = db.execute("SELECT check_in, check_out, cancelled FROM hotel_stay WHERE booking_id = %s",
                      (booking_id,)).fetchone()
    mails = [row[0] for row in db.execute("SELECT body FROM notification WHERE case_id = %s ORDER BY id",
                                          (case.case_id,)).fetchall()]
    db.rollback()
    return status, stay, mails


BEFORE = (date(2026, 12, 22), date(2026, 12, 27), False)
MOVED = (date(2026, 12, 23), date(2026, 12, 27), False)
HOTEL_CONTACT = "We could not update your hotel booking. Please contact an Issta representative about your hotel."


def test_an_alternative_sends_the_target_and_updates_the_stay(db):
    case, booking_id = chosen_case(db, 0)
    agent = Agent()

    assert finish_choice(db, agent.client, KEY, case.case_id, NOW) is True

    assert agent.bodies[0]["hotel"] == {"booking_id": booking_id, "check_in": "2026-12-23",
                                        "check_out": "2026-12-27", "late_arrival": True, "cancelled": False}
    status, stay, (mail,) = state(db, case, booking_id)
    assert (status, stay) == ("DONE", MOVED)
    assert hotel_line(MOVE) in mail and HOTEL_CONTACT not in mail


def test_a_refund_with_no_holds_cancels_the_stay(db):
    case, booking_id = chosen_case(db, 0, alternatives=0)
    agent = Agent()

    finish_choice(db, agent.client, KEY, case.case_id, NOW)

    assert agent.bodies[0]["hotel"]["cancelled"] is True
    status, stay, (mail,) = state(db, case, booking_id)
    assert (status, stay[2]) == ("DONE", True)
    assert hotel_line(CANCEL) in mail


def test_a_repeat_calls_nothing_and_writes_nothing(db):
    case, booking_id = chosen_case(db, 0)
    agent = Agent()
    finish_choice(db, agent.client, KEY, case.case_id, NOW)

    assert finish_choice(db, agent.client, KEY, case.case_id, NOW) is True
    assert len(agent.bodies) == 1
    assert len(state(db, case, booking_id)[2]) == 1


@pytest.mark.parametrize("alternatives", [1, 0])
def test_no_hotel_data_means_no_hotel_in_the_call(db, alternatives):
    case, _ = chosen_case(db, 0, hotel=False, alternatives=alternatives)
    agent = Agent()

    finish_choice(db, agent.client, KEY, case.case_id, NOW)

    assert all("hotel" not in body for body in agent.bodies)


def test_a_failed_hotel_change_stays_chosen_and_leaves_the_stay(db):
    case, booking_id = chosen_case(db, 0)

    assert finish_choice(db, Agent(hotel_failed).client, KEY, case.case_id, NOW) is False

    assert state(db, case, booking_id) == ("CHOSEN", BEFORE, [])


def test_the_third_timer_try_finishes_with_a_hotel_message_and_keeps_the_seat(db):
    case, booking_id = chosen_case(db, 0, alternatives=2)
    agent = Agent(hotel_failed)

    for _ in range(3):
        retry_choices(db, agent.client, KEY, LATER)

    status, stay, mails = state(db, case, booking_id)
    assert (status, stay) == ("DONE", BEFORE)
    assert mails[-1] == HOTEL_CONTACT
    assert all("Hotel:" not in mail for mail in mails)
    # Every call asked to CONFIRM hold 11; none ever asked to release it.
    assert all(body["confirm_hold_id"] == 11 and 11 not in body["release_hold_ids"] for body in agent.bodies)


def test_a_seat_confirmed_earlier_is_not_released_when_the_last_try_cannot_reach_the_supplier(db):
    case, booking_id = chosen_case(db, 0, alternatives=2)
    agent = Agent(hotel_failed, hotel_failed, down)

    for _ in range(3):
        retry_choices(db, agent.client, KEY, LATER)

    status, _, mails = state(db, case, booking_id)
    assert status == "DONE" and mails[-1] == HOTEL_CONTACT
    assert len(agent.bodies) == 3  # no fourth call that releases the holds


def test_a_failed_release_with_the_hotel_done_ends_normally(db):
    case, booking_id = chosen_case(db, 0, alternatives=2)

    for _ in range(3):
        retry_choices(db, Agent(release_failed).client, KEY, LATER)

    status, stay, mails = state(db, case, booking_id)
    assert (status, stay) == ("DONE", MOVED)
    assert HOTEL_CONTACT not in mails


def test_a_refund_whose_hotel_cannot_be_cancelled_ends_with_the_message(db):
    case, booking_id = chosen_case(db, 0, alternatives=0)

    for _ in range(3):
        retry_choices(db, Agent(down).client, KEY, LATER)

    status, stay, mails = state(db, case, booking_id)
    assert (status, stay) == ("DONE", BEFORE)
    assert mails[-1] == HOTEL_CONTACT


def test_when_the_seat_is_lost_the_hotel_is_not_touched(db):
    case, booking_id = chosen_case(db, 0, alternatives=2)
    agent = Agent(lambda r: httpx2.Response(409, json={}), ok)

    finish_choice(db, agent.client, KEY, case.case_id, NOW)

    status, stay, (mail,) = state(db, case, booking_id)
    assert (status, stay) == ("CONTACT", BEFORE)
    assert "hotel" not in agent.bodies[-1]  # the release of the failed choice
    assert hotel_line(CANCEL) in mail  # the refund can still be chosen


def test_the_page_after_a_failed_hotel_change_asks_to_contact(db, database_url, test_schema):
    case, _ = chosen_case(db, 0)
    for _ in range(3):
        retry_choices(db, Agent(hotel_failed).client, KEY, LATER)

    with new_connection(database_url, test_schema) as conn:
        html = render_page(build_page(conn, case.token, LATER)).body.decode()

    assert HOTEL_CONTACT in html and "Hotel:" not in html


def test_the_demo_shows_a_cancelled_stay(db):
    case, _ = chosen_case(db, 0, alternatives=0)
    finish_choice(db, Agent().client, KEY, case.case_id, NOW)

    (shown,) = load_demo(db, NOW)["cases"]

    assert shown["hotel"][0].endswith("(cancelled)")


@pytest.mark.parametrize(
    "text",
    [
        expired_text(1, 0, "http://x", CANCEL),
        failed_choice_text(1, 0, "http://x", CANCEL),
        expired_delay_text("9001", "D", "WAW", NOW, "http://x", CANCEL),
        failed_delay_choice_text("9001", "D", "WAW", NOW, "http://x", CANCEL),
    ],
)
def test_the_emails_that_offer_the_refund_say_what_happens_to_the_hotel(text):
    assert hotel_line(CANCEL) in text
