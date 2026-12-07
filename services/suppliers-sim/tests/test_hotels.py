"""Hotel reservations: add only when seeded, then set to a final state (safe to repeat)."""

import pytest

import app.db
import app.hotels

STAY = {"booking_id": 7, "check_in": "2026-12-22", "check_out": "2026-12-27"}
CHANGE = {"check_in": "2026-12-23", "check_out": "2026-12-27", "late_arrival": True, "cancelled": False}


@pytest.fixture
def hotels(client, db, test_schema, monkeypatch):
    # The shared fixtures do not know this table yet, so it is emptied and redirected here.
    db.execute("TRUNCATE hotel_reservation")
    db.commit()
    monkeypatch.setattr(app.hotels, "connect", lambda: app.db.connect(test_schema))
    return client


def add(hotels, *reservations):
    return hotels.post("/hotel-reservations", json={"reservations": list(reservations)})


def read(hotels, *ids):
    return hotels.get("/hotel-reservations", params={"booking_id": list(ids)}).json()


def test_a_new_reservation_is_booked_with_the_same_original_dates(hotels):
    assert add(hotels, STAY).json() == {"received": 1}

    assert read(hotels, 7) == [
        {
            "booking_id": 7,
            "original_check_in": "2026-12-22",
            "original_check_out": "2026-12-27",
            "check_in": "2026-12-22",
            "check_out": "2026-12-27",
            "late_arrival": False,
            "status": "BOOKED",
        }
    ]


def test_seeding_again_never_overwrites_a_changed_reservation(hotels):
    add(hotels, STAY)
    hotels.put("/hotel-reservations/7", json=CHANGE)

    add(hotels, STAY)

    assert read(hotels, 7)[0]["check_in"] == "2026-12-23"


def test_a_change_keeps_the_original_dates_and_can_be_repeated(hotels):
    add(hotels, STAY)

    first = hotels.put("/hotel-reservations/7", json=CHANGE)
    second = hotels.put("/hotel-reservations/7", json=CHANGE)

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert first.json()["original_check_in"] == "2026-12-22"
    assert first.json()["late_arrival"] is True


def test_a_cancellation_sets_the_status(hotels):
    add(hotels, STAY)

    answer = hotels.put("/hotel-reservations/7", json={**CHANGE, "cancelled": True})

    assert answer.json()["status"] == "CANCELLED"


def test_a_change_of_a_missing_reservation_is_404(hotels):
    assert hotels.put("/hotel-reservations/99", json=CHANGE).status_code == 404


def test_only_the_asked_reservations_are_returned(hotels):
    add(hotels, STAY, {**STAY, "booking_id": 8})

    assert [r["booking_id"] for r in read(hotels, 8, 99)] == [8]


@pytest.mark.parametrize("check_out", ["2026-12-22", "2026-12-21"])
def test_check_out_must_be_after_check_in(hotels, check_out):
    assert add(hotels, {**STAY, "check_out": check_out}).status_code == 422
    add(hotels, STAY)
    assert hotels.put("/hotel-reservations/7", json={**CHANGE, "check_in": check_out, "check_out": check_out}).status_code == 422
