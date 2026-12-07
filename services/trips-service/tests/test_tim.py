"""PR 9.2: the airline webhook with TIM, and the delay buttons of the demo page."""

import json
from datetime import timedelta

import httpx2
import pytest

from app.demo import get_demo_client
from app.main import app
from tests.test_delay_5h import (  # noqa: F401  (fixtures and helpers of the same world)
    BEFORE,
    KEY,
    SCHEDULED,
    api,
    book,
    empty_queue_url_cache,
    statuses,
    types,
    values,
    world,
)


def z(value):
    return value.isoformat().replace("+00:00", "Z")


def tim(api, minutes, **changes):
    body = {
        "type": "TIM",
        "flight_number": "123",
        "direction": "D",
        "scheduled_time": z(SCHEDULED),
        "notice_at": z(BEFORE),
        "new_time": z(SCHEDULED + timedelta(minutes=minutes)),
    }
    return api.post("/webhooks/airline", json=body | changes, headers={"X-Webhook-Key": KEY})


@pytest.mark.parametrize(
    "minutes, kind, jobs, blocks",
    [
        (150, "DELAY_2H", 0, 0),
        (330, "DELAY_5H", 1, 1),
        (540, "CANCELLED", 1, 2),  # the old flight, and the private block of the new time
        (-360, "EARLY", 0, 0),
    ],
)
def test_tim_uses_the_thresholds_of_the_feed(api, db, world, minutes, kind, jobs, blocks):
    book(db)

    response = tim(api, minutes)

    assert (response.status_code, response.json()) == (202, {"status": "accepted"})
    assert types(db) == [kind]
    assert (world.job_count(), len(world.blocks)) == (jobs, blocks)
    assert world.jobs_when_blocking == [0] * blocks


@pytest.mark.parametrize("minutes", [0, 119, -300])
def test_a_small_change_stores_nothing(api, db, world, minutes):
    book(db)

    response = tim(api, minutes)

    assert (response.status_code, response.json()) == (200, {"status": "ignored"})
    assert types(db) == []


def test_the_same_tim_twice_is_a_duplicate(api, db, world):
    book(db)
    tim(api, 330)

    assert tim(api, 330).json() == {"status": "duplicate"}
    assert (statuses(db), world.job_count()) == (["OPEN"], 1)


def test_the_departed_rule_applies_to_tim(api, db, world):
    book(db)
    world.now = SCHEDULED + timedelta(minutes=330)

    tim(api, 330)

    assert (types(db), statuses(db), world.job_count()) == (["DELAY_5H_DEPARTED"], ["CONTACT"], 0)


def test_seats_are_blocked_for_5h_even_without_bookings(api, db, world):
    assert tim(api, 330).json() == {"status": "ignored"}
    assert len(world.blocks) == 1


def test_if_the_seats_cannot_be_blocked_no_job_is_sent_and_a_repeat_completes(api, db, world):
    book(db)
    working = world.suppliers
    from app.suppliers import get_suppliers_client

    app.dependency_overrides[get_suppliers_client] = lambda: httpx2.Client(
        base_url="http://127.0.0.1:9", transport=httpx2.MockTransport(lambda r: httpx2.Response(500))
    )

    assert tim(api, 330).status_code == 502
    assert world.job_count() == 0

    app.dependency_overrides[get_suppliers_client] = lambda: working
    assert tim(api, 330).status_code == 200
    assert world.job_count() == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"new_time": None},
        {"new_time": "2026-12-08T20:00:00+02:00"},
        {"type": "CNL"},  # a cancellation has no new time
    ],
)
def test_a_wrong_body_is_422(api, db, world, changes):
    assert tim(api, 330, **changes).status_code == 422


def test_a_wrong_key_is_401(api, db, world):
    response = api.post("/webhooks/airline", json={}, headers={"X-Webhook-Key": "wrong"})

    assert response.status_code == 401


# --- the demo buttons ---


@pytest.fixture
def airline_calls():
    calls = []

    def handle(request):
        calls.append((request.url.path, json.loads(request.content)))
        return httpx2.Response(200, json={"trips_answer": "accepted"})

    app.dependency_overrides[get_demo_client] = lambda: httpx2.Client(
        base_url="http://127.0.0.1:9", transport=httpx2.MockTransport(handle)
    )
    yield calls


def test_the_demo_page_has_the_four_buttons(api, db, world):
    book(db)

    html = api.get("/demo").text

    for minutes, label in [(180, "Delay 3h"), (360, "Delay 6h"), (540, "Delay 9h"), (-360, "Advance 6h")]:
        assert f'name="minutes" value="{minutes}"' in html
        assert label in html


@pytest.mark.parametrize("minutes", [180, 360, 540, -360])
def test_a_button_asks_the_airline_to_send_the_new_time(api, db, world, airline_calls, minutes):
    flight_id, _ = book(db)

    response = api.post("/demo/delay", data={"flight_id": flight_id, "minutes": minutes}, follow_redirects=False)

    assert response.status_code == 303
    ((path, body),) = airline_calls
    assert path == "/airline/delays"
    assert body["new_time"] == z(SCHEDULED + timedelta(minutes=minutes))
    assert body["scheduled_time"] == z(SCHEDULED)


@pytest.mark.parametrize("data", [{"minutes": "60"}, {"minutes": "x"}, {}])
def test_another_number_of_minutes_is_refused(api, db, world, airline_calls, data):
    flight_id, _ = book(db)

    response = api.post("/demo/delay", data={"flight_id": flight_id} | data)

    assert response.status_code == 404
    assert airline_calls == []
