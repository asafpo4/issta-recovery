"""5.4: after the choice is stored, trips-service asks agent-service to run it, then sets the case DONE.

The agent is a FakeAgent (mock transport): no network. The database is the real test schema.
"""

import logging
import threading
from datetime import datetime, timezone

import httpx2
import psycopg
import pytest
from fastapi.testclient import TestClient

from app.agent import get_agent_client
from app.choice import complete
from app.internal import get_now
from app.main import app
from app.seed import sold_per_flight
from app.webhooks import get_db
from tests.helpers import FakeAgent, add_offered_case, add_return_leg, new_connection

UTC = timezone.utc
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
LATER = datetime(2099, 1, 1, tzinfo=UTC)
FORM = {"content-type": "application/x-www-form-urlencoded"}
SECRET = "SECRET-AGENT-TEXT"
KEY = "test-internal-key-0123456789"


@pytest.fixture
def api(db, database_url, test_schema):
    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_now] = lambda: NOW
    yield TestClient(app)
    app.dependency_overrides.clear()


def use(agent):
    app.dependency_overrides[get_agent_client] = lambda: agent.client
    return agent


def alt(number, hold, day=8):
    return {"flight_number": number, "scheduled_time": datetime(2026, 12, day, 13, 30, tzinfo=UTC),
            "expires_at": LATER, "compensation": "1530.00", "hold_id": hold}


def two_alternatives(db, **more):
    # offer_ids = [alternative 1 (hold 11), alternative 2 (hold 12), refund]
    return add_offered_case(db, alternatives=(alt("6H900", "11"), alt("6H901", "12", day=9)),
                            refund=("3060.00", "1530.00"), **more)


def choose(api, case, index):
    return api.post(f"/offers/{case.token}/choose", data={"offer_id": case.offer_ids[index]}, follow_redirects=False)


def state(db, case):
    db.rollback()
    case_status, booking_id, booking_status = db.execute(
        "SELECT c.status, b.id, b.status FROM case_ c JOIN booking b ON b.id = c.booking_id WHERE c.id = %s",
        (case.case_id,),
    ).fetchone()
    segments = {
        leg: (number, status)
        for leg, number, status in db.execute(
            "SELECT s.leg, f.flight_number, s.status FROM segment s JOIN flight f ON f.id = s.flight_id "
            "WHERE s.booking_id = %s",
            (booking_id,),
        )
    }
    notes = db.execute("SELECT channel, body FROM notification WHERE case_id = %s", (case.case_id,)).fetchall()
    return {"case": case_status, "booking": booking_status, "segments": segments, "notes": notes}


# ---------- the happy paths ----------


def test_alternative_choice_confirms_one_hold_releases_the_other_and_finishes(api, db):
    case = two_alternatives(db)
    agent = use(FakeAgent())

    response = choose(api, case, 1)  # the second alternative: hold 12

    assert response.status_code == 303
    assert len(agent.requests) == 1
    assert agent.body() == {"case_id": case.case_id, "confirm_hold_id": 12, "release_hold_ids": [11]}
    assert agent.requests[0].headers["X-Internal-Key"] == KEY
    assert agent.requests[0].headers["X-Request-ID"] == f"x{case.case_id}"
    now = state(db, case)
    assert now["case"] == "DONE"
    assert now["booking"] == "ACTIVE"
    assert now["segments"] == {"outbound": ("6H901", "confirmed")}  # the same leg, on the chosen flight
    assert len(now["notes"]) == 1
    channel, body = now["notes"][0]
    assert channel == "email" and "6H901" in body and "6H900" not in body
    assert "Test Traveler" not in body and "traveler@example.com" not in body and case.token not in body


def test_refund_choice_releases_every_hold_cancels_the_return_and_refunds_the_booking(api, db):
    case = two_alternatives(db)
    add_return_leg(db, case.case_id)
    agent = use(FakeAgent())

    response = choose(api, case, 2)

    assert response.status_code == 303
    assert agent.body() == {"case_id": case.case_id, "confirm_hold_id": None, "release_hold_ids": [11, 12]}
    now = state(db, case)
    assert now["case"] == "DONE" and now["booking"] == "REFUNDED"
    assert now["segments"] == {"outbound": ("6H123", "cancelled"), "return": ("6H999", "cancelled")}
    assert len(now["notes"]) == 1 and "3,060.00 NIS" in now["notes"][0][1]


def test_refund_of_the_return_flight_leaves_the_outbound_alone(api, db):
    case = add_offered_case(db, alternatives=(alt("6H900", "11"),), refund=("1530.00", "0.00"),
                            cancelled_flight_number="6H555", cancelled_leg=False)
    booking_id = db.execute("SELECT booking_id FROM case_ WHERE id = %s", (case.case_id,)).fetchone()[0]
    # Turn the booking's only segment into the RETURN leg (cancelled), and add a flown outbound segment.
    db.execute("UPDATE segment SET leg = 'return', status = 'cancelled' WHERE booking_id = %s", (booking_id,))
    flight_id = db.execute(
        "INSERT INTO flight (flight_number, direction, airport_code, scheduled_time) VALUES ('6H001', 'D', 'TLV', %s) "
        "RETURNING id", (datetime(2026, 12, 1, 8, 0, tzinfo=UTC),)).fetchone()[0]
    db.execute("INSERT INTO segment (booking_id, flight_id, leg, status) VALUES (%s, %s, 'outbound', 'confirmed')",
               (booking_id, flight_id))
    db.commit()
    agent = use(FakeAgent())

    choose(api, case, 1)

    now = state(db, case)
    assert agent.body()["confirm_hold_id"] is None
    assert now["case"] == "DONE" and now["booking"] == "REFUNDED"
    assert now["segments"] == {"outbound": ("6H001", "confirmed"), "return": ("6H555", "cancelled")}


def test_a_refund_only_contact_case_makes_no_agent_call_and_goes_straight_to_done(api, db):
    case = add_offered_case(db, status="CONTACT", refund=("2760.00", "0.00"))
    agent = use(FakeAgent())

    response = choose(api, case, 0)

    assert response.status_code == 303
    assert agent.requests == []
    now = state(db, case)
    assert now["case"] == "DONE" and now["booking"] == "REFUNDED"
    assert len(now["notes"]) == 1


# ---------- the agent fails ----------


@pytest.mark.parametrize(
    "respond",
    [
        lambda r: httpx2.Response(502, json={"error": SECRET}),
        lambda r: httpx2.Response(500, content=SECRET),
        lambda r: httpx2.Response(200, content=SECRET),
        lambda r: (_ for _ in ()).throw(httpx2.ReadTimeout(SECRET)),
        lambda r: (_ for _ in ()).throw(httpx2.ConnectError(SECRET)),
    ],
    ids=["502", "500", "bad-200", "timeout", "unreachable"],
)
def test_a_failed_agent_leaves_the_case_chosen_and_leaks_nothing(api, db, respond, caplog):
    case = two_alternatives(db)
    use(FakeAgent(respond))

    with caplog.at_level(logging.DEBUG):
        response = choose(api, case, 0)
        page = api.get(f"/offers/{case.token}")

    assert response.status_code == 303 and response.headers["location"] == f"/offers/{case.token}"
    now = state(db, case)
    assert now["case"] == "CHOSEN" and now["booking"] == "ACTIVE"
    assert now["segments"] == {"outbound": ("6H123", "cancelled")}
    assert now["notes"] == []
    assert page.status_code == 200 and "not finished it yet" in page.text and "Finish now" in page.text
    text = response.text + page.text + "\n".join(r.getMessage() for r in caplog.records)
    for forbidden in (SECRET, KEY, "127.0.0.1:9"):
        assert forbidden not in text


def test_a_409_fails_the_choice_at_once_and_leaks_nothing(api, db, caplog):
    case = two_alternatives(db)
    use(FakeAgent(lambda r: httpx2.Response(409, json={"error": SECRET})))

    with caplog.at_level(logging.DEBUG):
        response = choose(api, case, 0)
        page = api.get(f"/offers/{case.token}")
        again = choose(api, case, 1)  # the other alternative

    assert response.status_code == 303
    now = state(db, case)
    assert now["case"] == "CONTACT" and now["booking"] == "ACTIVE"
    assert now["segments"] == {"outbound": ("6H123", "cancelled")}
    assert len(now["notes"]) == 1
    assert "Choose the refund" in page.text and "Choose this flight" not in page.text
    assert again.status_code == 409
    text = response.text + page.text + "\n".join(r.getMessage() for r in caplog.records)
    for forbidden in (SECRET, KEY, "127.0.0.1:9"):
        assert forbidden not in text


# ---------- repeats ----------


def test_the_same_choice_on_a_chosen_case_runs_the_saga_again(api, db):
    case = two_alternatives(db)
    use(FakeAgent(lambda r: httpx2.Response(502)))
    choose(api, case, 0)
    assert state(db, case)["case"] == "CHOSEN"
    agent = use(FakeAgent())

    response = choose(api, case, 0)  # "Finish now"

    assert response.status_code == 303
    assert agent.body() == {"case_id": case.case_id, "confirm_hold_id": 11, "release_hold_ids": [12]}
    now = state(db, case)
    assert now["case"] == "DONE" and len(now["notes"]) == 1


def test_the_same_choice_on_a_done_case_makes_no_call_and_writes_nothing(api, db):
    case = two_alternatives(db)
    first = use(FakeAgent())
    choose(api, case, 0)
    assert len(first.requests) == 1
    before = state(db, case)
    second = use(FakeAgent())

    response = choose(api, case, 0)

    assert response.status_code == 303
    assert second.requests == []
    assert state(db, case) == before


@pytest.mark.parametrize("finish_first", [False, True])
def test_a_different_offer_is_409_with_no_call(api, db, finish_first):
    case = two_alternatives(db)
    use(FakeAgent() if finish_first else FakeAgent(lambda r: httpx2.Response(502)))
    choose(api, case, 0)
    agent = use(FakeAgent())
    before = state(db, case)

    response = choose(api, case, 1)

    assert response.status_code == 409
    assert agent.requests == []
    assert state(db, case) == before


def test_two_parallel_requests_for_one_choice_write_one_notification(db, database_url, test_schema):
    # Both may call the agent (every call is safe to repeat). Only one UPDATE ... WHERE status = 'CHOSEN' changes a row.
    app.dependency_overrides[get_now] = lambda: NOW

    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    try:
        for round_number in range(8):
            case = add_offered_case(
                db,
                alternatives=(alt(f"6H9{round_number}0", "11"), alt(f"6H9{round_number}1", "12", day=9)),
                refund=("3060.00", "1530.00"),
                cancelled_flight_number=f"6H2{round_number}0",
            )
            agent = use(FakeAgent())
            barrier = threading.Barrier(2)
            answers = []

            def post():
                client = TestClient(app)
                barrier.wait()
                answers.append(choose(client, case, 0).status_code)

            threads = [threading.Thread(target=post) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)

            now = state(db, case)
            assert answers == [303, 303], f"round {round_number}"
            assert now["case"] == "DONE", f"round {round_number}"
            assert len(now["notes"]) == 1, f"round {round_number}"
            assert 1 <= len(agent.requests) <= 2
    finally:
        app.dependency_overrides.clear()


# ---------- the connection, the segments ----------


def test_no_lock_is_held_while_the_agent_is_called(api, db, database_url, test_schema):
    case = two_alternatives(db)
    seen = []

    def respond(request):
        with new_connection(database_url, test_schema) as other:
            try:
                other.execute("SELECT id FROM case_ WHERE id = %s FOR UPDATE NOWAIT", (case.case_id,))
                seen.append(other.execute("SELECT status FROM case_ WHERE id = %s", (case.case_id,)).fetchone()[0])
            except psycopg.errors.LockNotAvailable:
                seen.append("locked")
            other.rollback()
        return httpx2.Response(200, json={"status": "done"})

    use(FakeAgent(respond))

    choose(api, case, 0)

    assert seen == ["CHOSEN"]  # the choice was already committed, and the row was free


@pytest.mark.parametrize("break_it", ["confirmed", "missing"])
@pytest.mark.parametrize("index", [0, 2], ids=["alternative", "refund"])
def test_a_segment_that_does_not_match_rolls_back_and_leaves_the_case_chosen(api, db, caplog, break_it, index):
    case = two_alternatives(db)
    if break_it == "confirmed":
        db.execute("UPDATE segment SET status = 'confirmed'")
    else:
        db.execute("DELETE FROM segment")
    db.commit()
    agent = use(FakeAgent())
    before = state(db, case)

    with caplog.at_level(logging.WARNING, logger="app.choice"):
        response = choose(api, case, index)

    assert response.status_code == 303
    assert len(agent.requests) == 1  # the saga ran; the local step is what failed
    after = state(db, case)
    assert after["case"] == "CHOSEN" and after["booking"] == "ACTIVE"
    assert after["segments"] == before["segments"] and after["notes"] == []
    assert any(f"case={case.case_id}" in record.getMessage() for record in caplog.records)


def test_refund_cancels_the_return_segment_only_when_it_is_confirmed(db):
    case = add_offered_case(db, status="CHOSEN", chosen=1, alternatives=(alt("6H900", "11"),),
                            refund=("3060.00", "1530.00"))
    add_return_leg(db, case.case_id, status="time_changed")

    assert complete(db, case.case_id) is True

    assert state(db, case)["segments"] == {"outbound": ("6H123", "cancelled"), "return": ("6H999", "time_changed")}


def test_complete_is_safe_to_repeat(db):
    case = add_offered_case(db, status="CHOSEN", chosen=1, alternatives=(alt("6H900", "11"),),
                            refund=("3060.00", "1530.00"))
    add_return_leg(db, case.case_id)

    assert complete(db, case.case_id) is True
    once = state(db, case)
    assert complete(db, case.case_id) is True

    assert state(db, case) == once
    assert len(once["notes"]) == 1


# ---------- the seats (decided by these tests) ----------


def test_a_seed_after_execute_does_not_lower_sold_on_the_new_flight(api, db):
    case = two_alternatives(db)
    new_key = ("6H900", "D", datetime(2026, 12, 8, 13, 30, tzinfo=UTC))
    before = sold_per_flight(db).get(new_key, 0)
    db.rollback()
    use(FakeAgent())

    choose(api, case, 0)

    # The agent confirmed 2 seats (the booking has 2 passengers). The seed sends sold from the segments.
    db.rollback()
    assert sold_per_flight(db)[new_key] == before + 2


def test_a_refund_frees_the_return_seats_in_the_next_seed(api, db):
    case = two_alternatives(db)
    add_return_leg(db, case.case_id)
    return_key = ("6H999", "A", datetime(2026, 12, 15, 10, 0, tzinfo=UTC))
    assert sold_per_flight(db)[return_key] == 2
    db.rollback()
    use(FakeAgent())

    choose(api, case, 2)

    db.rollback()
    assert return_key not in sold_per_flight(db)  # the cancelled segment no longer counts
