"""POST /seat-blocks/cancel: trips-service marks a block cancelled when the feed reports it. No webhook."""

import app.airline
from helpers import block, get_block

WHEN = "2026-12-08T12:00:00Z"
BODY = {"flight_number": "730", "direction": "D", "scheduled_time": WHEN}


def put(client, *blocks):
    assert client.put("/seat-blocks", json={"blocks": list(blocks)}).status_code == 200


def cancel(client, **changes):
    return client.post("/seat-blocks/cancel", json=BODY | changes)


def stored_cancelled_at(db):
    db.commit()  # a new read, so the service's commit is visible
    return [row[0] for row in db.execute("SELECT cancelled_at FROM seat_block ORDER BY id").fetchall()]


def test_the_block_is_cancelled_and_offers_no_seats(client, db):
    put(client, block("730", WHEN))

    response = cancel(client)

    assert (response.status_code, response.json()) == (200, {"status": "cancelled"})
    stored = get_block(client, "730", when=WHEN).json()
    assert (stored["cancelled"], stored["free"]) == (True, 0)


def test_a_repeat_keeps_the_first_moment(client, db):
    put(client, block("730", WHEN))
    cancel(client)
    first = stored_cancelled_at(db)

    response = cancel(client)

    assert response.json() == {"status": "cancelled"}
    assert stored_cancelled_at(db) == first


def test_only_that_flight_is_cancelled(client, db):
    put(client, block("730", WHEN), block("731", WHEN), block("730", WHEN, direction="A"))

    cancel(client)

    assert [moment is not None for moment in stored_cancelled_at(db)] == [True, False, False]


def test_a_flight_without_a_block_is_not_an_error(client, db):
    response = cancel(client, flight_number="999")

    assert (response.status_code, response.json()) == (200, {"status": "no_block"})


def test_a_time_without_a_zone_is_refused(client, db):
    assert cancel(client, scheduled_time="2026-12-08T12:00:00").status_code == 422


def test_it_sends_no_webhook(client, db, monkeypatch):
    # trips-service is the caller: a webhook back to it would be a loop.
    def fail(*args, **kwargs):
        raise AssertionError("a webhook was sent")

    monkeypatch.setattr(app.airline, "send_webhook", fail)
    put(client, block("730", WHEN))

    assert cancel(client).status_code == 200
