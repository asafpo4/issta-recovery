"""Tests for POST /offers/{token}/choose (the choice) and the buttons on GET /offers/{token}."""

import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.internal import get_now
from app.main import app
from app.webhooks import get_db
from tests.helpers import add_case, add_offered_case, new_connection, running_server, without_logo

UTC = timezone.utc
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
LATER = datetime(2099, 1, 1, tzinfo=UTC)
CLOCK = {"now": NOW}
TABLES = ["flight", "booking", "segment", "disruption", "case_", "offer", "notification"]
HEADERS = {
    "cache-control": "no-store",
    "referrer-policy": "no-referrer",
    "x-content-type-options": "nosniff",
    "x-robots-tag": "noindex",
}
CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; form-action 'self'; frame-ancestors 'none'"
FORM = {"content-type": "application/x-www-form-urlencoded"}


@pytest.fixture
def api(db, database_url, test_schema):
    # Every request gets its own connection on the test schema. The clock is NOW; a test can move CLOCK.
    CLOCK["now"] = NOW

    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_now] = lambda: CLOCK["now"]
    yield TestClient(app)
    app.dependency_overrides.clear()


def alt(flight_number="6H900", when=datetime(2026, 12, 8, 13, 30, tzinfo=UTC), expires=LATER, comp="1530.00"):
    return {"flight_number": flight_number, "scheduled_time": when, "expires_at": expires, "compensation": comp}


def standard_case(db, **more):
    # offer_ids = [alternative 1, alternative 2, refund]
    return add_offered_case(
        db,
        alternatives=(alt("6H900"), alt("6H901", when=datetime(2026, 12, 9, 7, 5, tzinfo=UTC))),
        refund=("3060.00", "1530.00"),
        **more,
    )


def choose(client, token, offer_id):
    return client.post(f"/offers/{token}/choose", data={"offer_id": str(offer_id)}, follow_redirects=False)


def post_raw(client, token, body: bytes):
    return client.post(f"/offers/{token}/choose", content=body, headers=FORM, follow_redirects=False)


def read_case(database_url, test_schema, case_id):
    with new_connection(database_url, test_schema) as conn:
        return conn.execute(
            "SELECT status, chosen_offer_id, chosen_at FROM case_ WHERE id = %s", (case_id,)
        ).fetchone()


def snapshot(database_url, test_schema):
    with new_connection(database_url, test_schema) as conn:
        return {t: conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in TABLES}


def check_headers(response):
    for name, value in HEADERS.items():
        assert response.headers[name] == value
    assert response.headers["content-security-policy"] == CSP


def check_error_page(response, status, token, words):
    assert response.status_code == status
    assert response.headers["content-type"].startswith("text/html")
    check_headers(response)
    assert words in response.text
    assert token not in response.text  # an error page never echoes the token


# ---------- a valid choice ----------


def test_choosing_an_alternative_gives_303_and_stores_the_choice(api, db, database_url, test_schema):
    case = standard_case(db)
    before = snapshot(database_url, test_schema)

    response = choose(api, case.token, case.offer_ids[1])

    assert response.status_code == 303
    assert response.headers["location"] == f"/offers/{case.token}"
    check_headers(response)  # the redirect carries the five headers too
    assert read_case(database_url, test_schema, case.case_id) == ("CHOSEN", case.offer_ids[1], NOW)
    after = snapshot(database_url, test_schema)
    changed = [t for t in TABLES if before[t] != after[t]]
    assert changed == ["case_"]  # nothing else is written in 5.2: no call, no notification, no segment change


def test_choosing_the_refund(api, db, database_url, test_schema):
    case = standard_case(db)
    assert choose(api, case.token, case.offer_ids[2]).status_code == 303
    assert read_case(database_url, test_schema, case.case_id) == ("CHOSEN", case.offer_ids[2], NOW)


def test_a_contact_case_with_a_token_can_choose_the_refund(api, db, database_url, test_schema):
    case = add_offered_case(db, status="CONTACT", refund=("2760.00", "0.00"))
    assert choose(api, case.token, case.offer_ids[0]).status_code == 303
    # Step 5.4: a refund-only case has nothing to confirm or release, so it goes straight to DONE (no agent call).
    assert read_case(database_url, test_schema, case.case_id) == ("DONE", case.offer_ids[0], NOW)


def test_a_contact_case_without_a_token_has_no_choice(api, db, database_url, test_schema):
    case_id = add_case(db, status="CONTACT")  # no token, no offers
    before = snapshot(database_url, test_schema)
    token = "C" * 43
    check_error_page(choose(api, token, 1), 404, token, "does not lead")
    assert snapshot(database_url, test_schema) == before
    assert read_case(database_url, test_schema, case_id)[0] == "CONTACT"


def test_an_open_case_with_a_token_has_no_choice(api, db, database_url, test_schema):
    case = add_offered_case(db, status="OPEN", refund=("920.00", "0.00"))
    check_error_page(choose(api, case.token, case.offer_ids[0]), 404, case.token, "does not lead")
    assert read_case(database_url, test_schema, case.case_id)[0] == "OPEN"


# ---------- the same offer again, a different offer ----------


def test_the_same_offer_twice_changes_nothing(api, db, database_url, test_schema):
    case = standard_case(db)
    assert choose(api, case.token, case.offer_ids[0]).status_code == 303
    first = snapshot(database_url, test_schema)
    CLOCK["now"] = NOW + timedelta(minutes=5)  # a later clock: chosen_at must keep the first moment

    response = choose(api, case.token, case.offer_ids[0])

    assert response.status_code == 303
    assert response.headers["location"] == f"/offers/{case.token}"
    assert snapshot(database_url, test_schema) == first
    assert read_case(database_url, test_schema, case.case_id)[2] == NOW


@pytest.mark.parametrize("status", ["CHOSEN", "DONE"])
def test_the_same_offer_on_a_chosen_or_done_case_is_303(api, db, status):
    case = standard_case(db, status=status, chosen=0)
    assert choose(api, case.token, case.offer_ids[0]).status_code == 303


@pytest.mark.parametrize("status", ["CHOSEN", "DONE"])
def test_a_different_offer_after_a_choice_is_409(api, db, database_url, test_schema, status):
    case = standard_case(db, status=status, chosen=0)
    before = snapshot(database_url, test_schema)
    for other in (case.offer_ids[1], case.offer_ids[2]):
        check_error_page(choose(api, case.token, other), 409, case.token, "already chose another option")
    assert snapshot(database_url, test_schema) == before


def test_a_choice_then_a_different_offer_through_the_endpoint(api, db, database_url, test_schema):
    case = standard_case(db)
    assert choose(api, case.token, case.offer_ids[0]).status_code == 303
    check_error_page(choose(api, case.token, case.offer_ids[2]), 409, case.token, "already chose another option")
    assert read_case(database_url, test_schema, case.case_id)[1] == case.offer_ids[0]


def test_a_double_click_after_the_token_expired_is_still_303(api, db, database_url, test_schema):
    # The idempotent check comes before the expiry check, and before the booking check.
    case = standard_case(db, token_expires_at=NOW + timedelta(hours=1))
    assert choose(api, case.token, case.offer_ids[2]).status_code == 303
    CLOCK["now"] = NOW + timedelta(hours=2)  # the token has now expired
    with new_connection(database_url, test_schema) as conn:
        conn.execute("UPDATE booking SET status = 'CANCELLED'")
        conn.commit()

    assert choose(api, case.token, case.offer_ids[2]).status_code == 303  # the same offer: still 303
    check_error_page(choose(api, case.token, case.offer_ids[0]), 409, case.token, "already chose another option")
    assert api.get(f"/offers/{case.token}").status_code == 200  # and the page still shows the choice


def test_two_threads_choosing_different_offers_give_one_303_and_one_409(api, db, database_url, test_schema):
    for round_number in range(8):
        case = standard_case(db) if round_number == 0 else add_offered_case(
            db,
            alternatives=(alt(f"7H{round_number}0"), alt(f"7H{round_number}1", when=datetime(2026, 12, 9, 7, 5, tzinfo=UTC))),
            refund=("3060.00", "1530.00"),
            cancelled_flight_number=f"7H{round_number}9",
        )
        barrier = threading.Barrier(2)
        results = {}

        def run(offer_id):
            client = TestClient(app)  # one client per thread
            barrier.wait()
            results[offer_id] = choose(client, case.token, offer_id)

        a, b = case.offer_ids[0], case.offer_ids[1]
        threads = [threading.Thread(target=run, args=(offer_id,)) for offer_id in (a, b)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)

        codes = sorted(r.status_code for r in results.values())
        assert codes == [303, 409]
        winner = next(offer_id for offer_id, r in results.items() if r.status_code == 303)
        assert read_case(database_url, test_schema, case.case_id)[1] == winner  # one chosen offer, the winner's


# ---------- refused choices: nothing changes ----------


def test_an_inactive_booking_is_410(api, db, database_url, test_schema):
    case = standard_case(db, booking_status="CANCELLED")
    before = snapshot(database_url, test_schema)
    check_error_page(choose(api, case.token, case.offer_ids[0]), 410, case.token, "no longer available")
    assert snapshot(database_url, test_schema) == before


@pytest.mark.parametrize("delta", [timedelta(0), timedelta(seconds=-1), timedelta(days=-3)])
def test_an_expired_token_is_410(api, db, database_url, test_schema, delta):
    case = standard_case(db, token_expires_at=NOW + delta)
    before = snapshot(database_url, test_schema)
    check_error_page(choose(api, case.token, case.offer_ids[2]), 410, case.token, "has expired")
    assert snapshot(database_url, test_schema) == before


def test_a_contact_case_with_an_expired_token_is_410(api, db):
    case = add_offered_case(db, status="CONTACT", refund=("920.00", "0.00"), token_expires_at=NOW)
    check_error_page(choose(api, case.token, case.offer_ids[0]), 410, case.token, "has expired")


def test_an_alternative_whose_hold_ended_is_409_but_the_refund_is_allowed(api, db, database_url, test_schema):
    case = add_offered_case(
        db,
        alternatives=(alt("6H900", expires=NOW), alt("6H901", expires=NOW + timedelta(hours=3))),
        refund=("3060.00", "1530.00"),
        token_expires_at=NOW + timedelta(hours=3),
    )
    before = snapshot(database_url, test_schema)
    check_error_page(choose(api, case.token, case.offer_ids[0]), 409, case.token, "This hold ended")
    assert snapshot(database_url, test_schema) == before

    assert choose(api, case.token, case.offer_ids[1]).status_code == 303  # the other alternative still holds
    assert read_case(database_url, test_schema, case.case_id)[1] == case.offer_ids[1]


def test_the_refund_is_allowed_while_every_alternative_hold_ended(api, db, database_url, test_schema):
    case = add_offered_case(
        db,
        alternatives=(alt("6H900", expires=NOW - timedelta(hours=1)),),
        refund=("3060.00", "1530.00"),
        token_expires_at=NOW + timedelta(hours=3),
    )
    assert choose(api, case.token, case.offer_ids[1]).status_code == 303
    assert read_case(database_url, test_schema, case.case_id)[1] == case.offer_ids[1]


def test_an_offer_of_another_case_is_404(api, db, database_url, test_schema):
    mine = standard_case(db)
    other = add_offered_case(
        db, alternatives=(alt("8H100", when=datetime(2026, 12, 10, 7, 5, tzinfo=UTC)),),
        refund=("100.00", "0.00"), cancelled_flight_number="8H199",
    )
    before = snapshot(database_url, test_schema)
    check_error_page(choose(api, mine.token, other.offer_ids[0]), 404, mine.token, "does not lead")
    assert snapshot(database_url, test_schema) == before


def test_an_offer_id_that_does_not_exist_is_404(api, db):
    case = standard_case(db)
    check_error_page(choose(api, case.token, 999999), 404, case.token, "does not lead")


@pytest.mark.parametrize(
    "body",
    [
        b"", b"x=1", b"offer_id=", b"offer_id=abc", b"offer_id=0", b"offer_id=-1", b"offer_id=1.5",
        b"offer_id=%201", b"offer_id=1%20", b"offer_id=" + b"9" * 40, b"offer_id=%D9%A3",  # an Arabic digit
        b"offer_id=%FF", b"offer_id=1&offer_id=2", b'{"offer_id": 1}',
    ],
)
def test_a_bad_offer_id_is_a_404_page_not_json(api, db, database_url, test_schema, body):
    case = standard_case(db)
    before = snapshot(database_url, test_schema)
    response = post_raw(api, case.token, body)
    check_error_page(response, 404, case.token, "does not lead")
    assert snapshot(database_url, test_schema) == before


@pytest.mark.parametrize("token", ["abc", "a" * 44, "a" * 42 + "!", "A" * 43])
def test_a_bad_or_unknown_token_is_a_404_page(api, db, token):
    response = without_logo(choose(api, token, 1))
    check_error_page(response, 404, token, "does not lead")


def test_a_get_on_the_choose_path_is_refused_and_changes_nothing(api, db, database_url, test_schema):
    case = standard_case(db)
    response = api.get(f"/offers/{case.token}/choose?offer_id={case.offer_ids[0]}")
    assert response.status_code == 405  # a link scanner opening the URL must not choose anything
    assert read_case(database_url, test_schema, case.case_id)[0] == "OFFERED"


# ---------- the buttons on the GET page ----------


def forms(text):
    """(action, offer_id) of every form on the page."""
    found = []
    for match in re.finditer(r'<form method="post" action="([^"]+)">(.*?)</form>', text, re.S):
        offer_id = re.search(r'name="offer_id" value="(\d+)"', match.group(2))
        found.append((match.group(1), int(offer_id.group(1))))
    return found


def get_forms(text):
    """(action, offer) of every GET form on the offers page: since slice 2a a choice button leads to the confirm page."""
    return [(a, int(o)) for a, o in re.findall(r'<form method="get" action="([^"]+)">\s*<input type="hidden" name="offer" value="(\d+)">', text)]


def test_the_offers_page_has_one_button_per_offer_including_the_refund(api, db):
    case = standard_case(db)
    text = api.get(f"/offers/{case.token}").text
    assert get_forms(text) == [(f"/offers/{case.token}/confirm", offer_id) for offer_id in case.offer_ids]
    assert text.count("<form") == 3 and 'method="post"' not in text


def test_an_alternative_whose_hold_ended_has_no_button(api, db):
    case = add_offered_case(
        db,
        alternatives=(alt("6H900", expires=NOW - timedelta(minutes=1)), alt("6H901", expires=NOW + timedelta(hours=2))),
        refund=("3060.00", "1530.00"),
        token_expires_at=NOW + timedelta(hours=2),
    )
    text = api.get(f"/offers/{case.token}").text
    assert [offer_id for _, offer_id in get_forms(text)] == [case.offer_ids[1], case.offer_ids[2]]


def test_a_contact_case_with_a_token_has_only_the_refund_button(api, db):
    case = add_offered_case(db, status="CONTACT", refund=("2760.00", "0.00"))
    text = api.get(f"/offers/{case.token}").text
    assert get_forms(text) == [(f"/offers/{case.token}/confirm", case.offer_ids[0])]


def test_the_chosen_page_has_a_finish_now_button_for_the_chosen_offer(api, db):
    case = standard_case(db, status="CHOSEN", chosen=1)
    text = api.get(f"/offers/{case.token}").text
    assert forms(text) == [(f"/offers/{case.token}/choose", case.offer_ids[1])]  # only the chosen offer
    assert "Finish now" in text
    assert "We recorded your choice" in text and "finishing it" in text


def test_the_done_page_has_no_buttons(api, db):
    case = standard_case(db, status="DONE", chosen=1)
    text = api.get(f"/offers/{case.token}").text
    assert "<form" not in text and "Finish now" not in text


def test_error_pages_have_no_forms(api, db):
    expired = standard_case(db, token_expires_at=NOW)
    text = api.get(f"/offers/{expired.token}").text
    assert "<form" not in text
    assert "<form" not in api.get("/offers/" + "Z" * 43).text


def test_the_finish_now_button_posts_the_same_choice_again(api, db, database_url, test_schema):
    # What the button sends is the same request as the first choice: 303, nothing changes.
    case = standard_case(db, status="CHOSEN", chosen=2)
    page = api.get(f"/offers/{case.token}").text
    (action, offer_id), = forms(page)
    before = snapshot(database_url, test_schema)
    response = api.post(action, data={"offer_id": str(offer_id)}, follow_redirects=False)
    assert response.status_code == 303
    assert snapshot(database_url, test_schema) == before


# ---------- the token stays out of the log, also on a POST ----------


def test_a_real_server_does_not_log_the_token_of_a_post(db, database_url, test_schema):
    case = standard_case(db)

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None  # a 303 raises HTTPError: we want to see it, not follow it

    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_now] = lambda: NOW
    try:
        with running_server(app) as (port, lines):
            data = urllib.parse.urlencode({"offer_id": case.offer_ids[0]}).encode()
            request = urllib.request.Request(f"http://127.0.0.1:{port}/offers/{case.token}/choose", data=data)
            with pytest.raises(urllib.error.HTTPError) as caught:
                urllib.request.build_opener(NoRedirect).open(request, timeout=5)
            assert caught.value.code == 303
            caught.value.close()  # the error holds the open socket: close it (no ResourceWarning)
    finally:
        app.dependency_overrides.clear()
    post_lines = [line for line in lines if "POST " in line]
    assert len(post_lines) == 1
    assert '"POST /offers/<hidden>/choose HTTP/1.1" 303' in post_lines[0]
    assert all(case.token not in line for line in lines)


# ---------- the size of the form body (5.4) ----------

import asyncio  # noqa: E402

from starlette.requests import Request  # noqa: E402

from app.pages import MAX_FORM_BYTES, read_form  # noqa: E402
from app.agent import get_agent_client  # noqa: E402
from tests.helpers import FakeAgent  # noqa: E402


def one_case(db):
    return add_offered_case(db, alternatives=(alt(),), refund=("3060.00", "1530.00"))


def chunks(total_chunks, size=100):
    for _ in range(total_chunks):
        yield b"x" * size


def case_status(db, case_id):
    db.rollback()
    return db.execute("SELECT status FROM case_ WHERE id = %s", (case_id,)).fetchone()[0]


def test_a_large_body_with_a_content_length_is_refused_with_the_404_page(api, db):
    case = one_case(db)
    agent = FakeAgent()
    app.dependency_overrides[get_agent_client] = lambda: agent.client
    body = b"offer_id=" + str(case.offer_ids[0]).encode() + b"&pad=" + b"x" * 5000

    response = api.post(f"/offers/{case.token}/choose", content=body, headers=FORM)

    assert response.status_code == 404
    assert case_status(db, case.case_id) == "OFFERED"
    assert agent.requests == []


@pytest.mark.parametrize("length", ["abc", "-1", "1e3", " ", "1001", "99999999999999999999"])
def test_a_bad_content_length_is_refused_without_reading_the_body(api, db, length):
    case = one_case(db)
    form = f"offer_id={case.offer_ids[0]}".encode()

    response = api.post(f"/offers/{case.token}/choose", content=form, headers={**FORM, "content-length": length})

    assert response.status_code == 404
    assert case_status(db, case.case_id) == "OFFERED"


def test_a_body_without_content_length_is_read_with_the_cap_and_accepted_when_small(api, db):
    case = one_case(db)
    agent = FakeAgent()
    app.dependency_overrides[get_agent_client] = lambda: agent.client
    form = f"offer_id={case.offer_ids[0]}".encode()

    def stream():
        yield form[:4]
        yield form[4:]

    request = api.build_request("POST", f"/offers/{case.token}/choose", content=stream(), headers=FORM)
    assert "content-length" not in request.headers  # chunked: no Content-Length
    response = api.send(request, follow_redirects=False)

    assert response.status_code == 303
    assert case_status(db, case.case_id) == "DONE"


def test_a_chunked_body_over_the_cap_is_refused(api, db):
    case = one_case(db)
    request = api.build_request("POST", f"/offers/{case.token}/choose", content=chunks(50), headers=FORM)
    assert "content-length" not in request.headers

    response = api.send(request, follow_redirects=False)

    assert response.status_code == 404
    assert case_status(db, case.case_id) == "OFFERED"


def test_read_form_stops_reading_after_the_cap():
    consumed = []

    async def receive():
        consumed.append(1)
        return {"type": "http.request", "body": b"x" * 500, "more_body": True}

    scope = {"type": "http", "method": "POST", "headers": [], "path": "/", "query_string": b""}

    result = asyncio.run(read_form(Request(scope, receive)))

    assert result is None
    assert len(consumed) <= 3  # 500 bytes per chunk: the third chunk passes 1000
    assert MAX_FORM_BYTES == 1000


def test_read_form_returns_the_whole_small_body():
    sent = iter([{"type": "http.request", "body": b"offer_", "more_body": True},
                 {"type": "http.request", "body": b"id=5", "more_body": False}])

    async def receive():
        return next(sent)

    scope = {"type": "http", "method": "POST", "headers": [(b"content-length", b"10")], "path": "/", "query_string": b""}

    assert asyncio.run(read_form(Request(scope, receive))) == b"offer_id=5"


def test_read_form_refuses_a_content_length_that_is_not_ascii_digits():
    async def receive():
        raise AssertionError("the body must not be read")

    scope = {"type": "http", "method": "POST", "headers": [(b"content-length", b"\xb2")], "path": "/", "query_string": b""}

    assert asyncio.run(read_form(Request(scope, receive))) is None
