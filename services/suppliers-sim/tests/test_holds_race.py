"""Race tests: two requests for the same seats at the same moment, on the real Postgres.

No long sleeps. Threads start together with a Barrier, and the lock test asks
Postgres itself whether the second connection is waiting.
"""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from app.main import app as fastapi_app
from helpers import FLIGHT_TIME, block, get_block, hold_seats

HELD_UPDATE = "UPDATE seat_block SET held = held + %s WHERE flight_number = '6H123'"
WAIT_LIMIT = 10  # seconds: only a limit so a broken test fails instead of hanging


def open_connection(database_url, schema):
    """A new connection on the test schema. Not autocommit: we commit by hand."""
    conn = psycopg.connect(database_url)
    conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
    conn.commit()
    return conn


def wait_until(condition):
    """Poll a condition until it is true, or fail after WAIT_LIMIT seconds."""
    deadline = time.monotonic() + WAIT_LIMIT
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.01)
    pytest.fail("the condition did not become true in time")


def race(barrier, request):
    """Wait for the other thread, then send the request. Each thread has its own client."""
    local_client = TestClient(fastapi_app)
    barrier.wait(timeout=WAIT_LIMIT)
    return request(local_client)


def two_at_once(request_a, request_b):
    """Run two requests in two threads, released together by a barrier. Returns both responses."""
    barrier = threading.Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(race, barrier, request_a)
        second = pool.submit(race, barrier, request_b)
        return first.result(timeout=WAIT_LIMIT * 2), second.result(timeout=WAIT_LIMIT * 2)


def test_second_update_waits_for_the_row_lock_then_fails_on_the_check(client, db, database_url, test_schema):
    client.put("/seat-blocks", json={"blocks": [block(total=20, sold=7)]})  # 13 seats are free
    conn_a = open_connection(database_url, test_schema)
    conn_b = open_connection(database_url, test_schema)
    pid_b = conn_b.info.backend_pid
    outcome = {}

    def run_b():
        try:
            conn_b.execute(HELD_UPDATE, (13,))
            conn_b.commit()
            outcome["error"] = None
        except psycopg.errors.CheckViolation as error:
            outcome["error"] = error

    try:
        conn_a.execute(HELD_UPDATE, (13,))  # A takes the last 13 seats and does NOT commit
        thread_b = threading.Thread(target=run_b)
        thread_b.start()

        # B is blocked on A's row lock. Postgres says so in pg_stat_activity.
        def b_waits_for_lock():
            row = db.execute("SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s", (pid_b,)).fetchone()
            return row is not None and row[0] == "Lock"

        wait_until(b_waits_for_lock)
        assert thread_b.is_alive()
        assert "error" not in outcome  # B has not finished

        conn_a.commit()  # A releases the lock: B continues and sees the new numbers
        thread_b.join(timeout=WAIT_LIMIT)
        assert not thread_b.is_alive()
        assert isinstance(outcome["error"], psycopg.errors.CheckViolation)
        assert outcome["error"].diag.constraint_name == "seat_block_seats_ck"
    finally:
        conn_a.close()
        conn_b.close()

    assert db.execute("SELECT sold, held FROM seat_block").fetchone() == (7, 13)  # only A's seats


def test_two_requests_for_the_last_seat_give_one_201_and_one_409(client):
    flights = [f"6H{n}" for n in range(500, 520)]  # 20 fresh flights
    client.put("/seat-blocks", json={"blocks": [block(number=f, total=20, sold=19) for f in flights]})

    for flight in flights:
        first, second = two_at_once(
            lambda c, f=flight: hold_seats(c, 1, case_id="case-a", number=f),
            lambda c, f=flight: hold_seats(c, 1, case_id="case-b", number=f),
        )

        assert sorted([first.status_code, second.status_code]) == [201, 409]
        seats = get_block(client, number=flight).json()
        assert seats["held"] == 1  # exactly one winner
        assert seats["free"] == 0  # never below 0


def test_two_requests_with_the_same_key_make_one_hold(client, db):
    client.put("/seat-blocks", json={"blocks": [block(total=20, sold=7)]})

    first, second = two_at_once(
        lambda c: hold_seats(c, 3, case_id="case-1"),
        lambda c: hold_seats(c, 3, case_id="case-1"),
    )

    assert sorted([first.status_code, second.status_code]) == [200, 201]
    assert first.json()["id"] == second.json()["id"]
    assert db.execute("SELECT count(*) FROM seat_hold").fetchone()[0] == 1
    seats = get_block(client, when=FLIGHT_TIME).json()
    assert seats["held"] == 3  # counted once, not 6
    assert seats["free"] == 10
