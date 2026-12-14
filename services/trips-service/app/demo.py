"""The demo page (step 5.5): GET /demo is the operations dashboard (flights by day, map, cases), POST /demo/cancel cancels a flight.

WHO MAY USE IT. The page shows the offer tokens (they are secrets), so it is protected:
- APP_ENV=local: open, because the service listens on 127.0.0.1 only (scripts/dev.sh passes --host 127.0.0.1).
  (The 127.0.0.1 rule in config.py only checks the OUTGOING addresses, so it is not what protects this page.)
- anywhere else without DEMO_KEY: every route answers 404 and does nothing.
- anywhere else with DEMO_KEY: the browser asks for a password (HTTP Basic, any user name), and every button
  also sends a form token. The token is needed because the browser adds a saved password to a form posted by
  ANOTHER site too, and over plain http it sends no Sec-Fetch-Site header to tell the two apart.

The timer buttons (POST /demo/timers, step 10.5) run the choice retries and the timers at now, +11 minutes or +25
hours. They affect every case: the demo is one database.

The cancel acts like the airline: it asks suppliers-sim to cancel the flight, and suppliers-sim then sends
the CNL webhook back to this service. Nothing is cancelled by writing to our own tables here.
"""

import base64
import hashlib
import hmac
import logging
import re
import uuid
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from urllib.parse import parse_qs

import httpx2
import psycopg
from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse

from app.agent import get_agent_client
from app.config import get_settings
from app.feed import flight_number as normalize_flight_number
from app.internal import get_now
from app import route_map, texts
from app.messages import ISRAEL
from app.pages import PAGE_HEADERS, TOKEN_SHAPE, Page, parse_id_field, read_form, render_page
from app.route_map import CITY_NAMES
from app.texts import lang_of, page_url
from app.timers import retry_choices, run_timers
from app.webhooks import get_db

log = logging.getLogger(__name__)
router = APIRouter(tags=["demo"])

CONNECT_TIMEOUT_S = 2
WRITE_TIMEOUT_S = 5
# suppliers-sim itself waits up to 10 s for our webhook (which also sends the job to the queue), so the
# read timeout must be longer than that.
READ_TIMEOUT_S = 20
MAX_ROWS = 200
# The delay buttons, in minutes (negative = earlier). No other number is accepted from the form.
TIME_CHANGES = {180: "Delay 3h", 360: "Delay 6h", 540: "Delay 9h", -360: "Advance 6h"}
TRIPS_ANSWERS = {"accepted", "duplicate", "ignored"}  # what suppliers-sim reports in "trips_answer"
# The timer buttons: minutes the clock is moved (0 = now). No other number is accepted from the form.
TIMER_SHIFTS = {0: "Run timers now", 11: "Run timers as 11 minutes later", 1500: "Run timers as 25 hours later"}

# The texts of these pages are keys (texts.py), so they show in the page's language.
NOT_HERE = Page(404, "message.html", {"title_key": "demo.not_here.title", "text_key": "demo.not_here.text"})
FORBIDDEN = Page(403, "message.html", {"title_key": "demo.refused.title", "text_key": "demo.refused.text"})
LOGIN = Page(401, "message.html", {"title_key": "demo.login.title", "text_key": "demo.login.text"})
FAILED = Page(
    502,
    "message.html",
    {"title_key": "demo.failed.title", "text_key": "demo.failed.text", "back": "/demo"},
)

# Asks the browser for the password. The page headers are kept: this answer is never cached either.
PASSWORD_HEADERS = {**PAGE_HEADERS, "WWW-Authenticate": 'Basic realm="demo", charset="UTF-8"'}

# The flights the demo can cancel or delay: future flights that are still confirmed, on ACTIVE bookings, in two
# groups by the leg of the booking: outbound and return. Each group has its OWN row limit, so a full outbound group
# can never push the return flights out of the page (they leave 4 to 11 days after the outbound ones).
# The cancel and delay buttons use these same queries, so a flight that is not in a table cannot be touched.
# The scenario flights (9001 outbound, 9004 return, app/scenario.py) are first in their group: they are days
# ahead, past the row limit of a normal seed.
# Flights that already left are left out on purpose: the seed creates them (travelers already abroad).
FLIGHTS_QUERY = """
    SELECT f.id, f.flight_number, f.direction, f.airport_code, f.scheduled_time, SUM(b.passenger_count)
    FROM segment s
    JOIN booking b ON b.id = s.booking_id
    JOIN flight f ON f.id = s.flight_id
    WHERE s.leg = %s AND s.status = 'confirmed' AND b.status = 'ACTIVE' AND f.scheduled_time > %s
      AND (%s OR f.flight_number = ANY(%s) OR f.airport_code = ANY(%s))
    GROUP BY f.id
    ORDER BY (f.flight_number = %s) DESC, f.scheduled_time, f.flight_number
    LIMIT %s
"""
SCENARIO_FLIGHT = {"outbound": "9001", "return": "9004"}  # first in its group
LEG_LABELS = {"outbound": "Outbound flight", "return": "Return flight"}  # shown on every row
CASES_QUERY = """
    SELECT c.id, c.status, c.token, f.flight_number
    FROM case_ c
    JOIN disruption d ON d.id = c.disruption_id
    JOIN flight f ON f.id = d.flight_id
    ORDER BY c.id DESC
    LIMIT %s
"""
# The color of a status chip (ui.css). The status word is always written, so the color only helps.
STATUS_CHIPS = {"OFFERED": "chip-warn", "CONTACT": "chip-danger", "DONE": "chip-ok"}
# The tiles and the map: the flights of the same kind as the lists, today and tomorrow, counted by Israel date.
DAY_COUNTS_QUERY = """
    SELECT (f.scheduled_time AT TIME ZONE 'Asia/Jerusalem')::date, f.airport_code, COUNT(DISTINCT f.id)
    FROM segment s
    JOIN booking b ON b.id = s.booking_id
    JOIN flight f ON f.id = s.flight_id
    WHERE s.status = 'confirmed' AND b.status = 'ACTIVE' AND f.scheduled_time > %s AND f.scheduled_time < %s
    GROUP BY 1, 2
"""
STATUS_COUNTS_QUERY = "SELECT status, COUNT(*) FROM case_ GROUP BY status"  # all cases, not only the listed ones


@lru_cache
def get_demo_client() -> httpx2.Client:
    # One client per process, for suppliers-sim. No network call happens here. Tests replace this dependency.
    return httpx2.Client(
        base_url=get_settings().suppliers_url,
        timeout=httpx2.Timeout(
            connect=CONNECT_TIMEOUT_S, read=READ_TIMEOUT_S, write=WRITE_TIMEOUT_S, pool=CONNECT_TIMEOUT_S
        ),
        follow_redirects=False,  # a 3xx is an error
    )


def _link(token: str | None, base_url: str) -> str | None:
    # Only a token of the right shape becomes a link. The start of the link is the setting, never the request.
    if token is None or not TOKEN_SHAPE.fullmatch(token):
        return None
    return f"{base_url.rstrip('/')}/offers/{token}"


MAX_SEARCH = 40  # characters: a longer search matches nothing


def parse_search(text: str) -> tuple[list[str], list[str]]:
    """What a search text looks for: (flight numbers, airport codes). Both lists empty = nothing matches.

    A flight number is matched with or without the airline code and space ("6H 890", "6H890", "890"). Three letters
    are an airport code: a code we know matches only that airport (the map links to it, and "BER" is also inside
    "Bergamo"). Any other text is matched inside a city name, in English or Hebrew, ignoring case. A text longer than
    MAX_SEARCH matches nothing (the page never scans for a long text)."""
    text = text.strip()
    if not text or len(text) > MAX_SEARCH:
        return [], []
    if text.upper() in CITY_NAMES:
        return [], [text.upper()]
    numbers: list[str] = []
    try:
        numbers.append(normalize_flight_number(text))
    except ValueError:
        pass  # not a number: the text is a code or a city
    codes: list[str] = []
    if re.fullmatch(r"[A-Za-z]{3}", text):
        codes.append(text.upper())
    folded = text.casefold()
    for code, (english, hebrew) in CITY_NAMES.items():
        if (folded in english.casefold() or folded in hebrew.casefold()) and code not in codes:
            codes.append(code)
    return numbers, codes


def list_flights(
    conn: psycopg.Connection,
    now: datetime,
    leg: str = "outbound",
    lang: str = "en",
    search: tuple[list[str], list[str]] | None = None,
) -> list[dict]:
    """One group of the page: the flights with a booking on this leg. leg is "outbound" or "return" (our own
    constant, never a value from a request). lang is the page's language: the labels and the route follow it.

    search = None: every flight. search = (numbers, codes) from parse_search: only the matching flights. The filter
    is in SQL, before the row limit, so a flight that matches is never cut off by the limit."""
    search_all = search is None
    numbers, codes = search or ([], [])
    rows = conn.execute(
        FLIGHTS_QUERY,
        (leg, now, search_all, numbers, codes, SCENARIO_FLIGHT[leg], MAX_ROWS),
    ).fetchall()
    return [
        {
            "leg": leg,
            "leg_label": texts.t("demo.leg." + leg, lang),
            "id": flight_id,
            "flight_number": number,
            "direction": direction,
            "airport_code": airport,
            "scheduled_time": scheduled,
            "passengers": passengers,
        }
        for flight_id, number, direction, airport, scheduled, passengers in rows
    ]


def group_by_day(flights: list[dict], now: datetime, lang: str = "en", searching: bool = False) -> list[dict]:
    """Both directions as one list in time order, split by the date in Israel. Today and tomorrow are open; while
    searching every day is open, because a day is listed only when it has a match."""
    today = now.astimezone(ISRAEL).date()
    by_date: dict[date, list[dict]] = {}
    for flight in sorted(flights, key=lambda f: (f["scheduled_time"], f["flight_number"])):
        local = flight["scheduled_time"].astimezone(ISRAEL)
        row = {
            **flight,
            "time": local.strftime("%H:%M"),
            "city": route_map.city_name(flight["airport_code"], lang),
            "passengers_text": texts.passengers_count(flight["passengers"], lang),
        }
        by_date.setdefault(local.date(), []).append(row)
    days = []
    for day, rows in by_date.items():
        ahead = (day - today).days
        tag = {0: "demo.today", 1: "demo.tomorrow"}.get(ahead)
        days.append(
            {
                "tag": texts.t(tag, lang) if tag else None,
                "title": texts.day_title(day, lang),
                "count_text": texts.flights_count(len(rows), lang),
                "open": searching or ahead <= 1,
                "flights": rows,
            }
        )
    return days


def load_summary(conn: psycopg.Connection, now: datetime) -> dict:
    """The numbers of the tiles and the map. They have their own queries: the row limit of the lists and the search
    never change them."""
    today = now.astimezone(ISRAEL).date()
    end = datetime.combine(today + timedelta(days=2), time.min, tzinfo=ISRAEL)  # midnight after tomorrow
    today_by_airport: dict[str, int] = {}
    tomorrow = 0
    for day, airport, count in conn.execute(DAY_COUNTS_QUERY, (now, end)).fetchall():
        if day == today:
            today_by_airport[airport] = count
        else:
            tomorrow += count
    statuses = dict(conn.execute(STATUS_COUNTS_QUERY).fetchall())
    return {
        "flights_today": sum(today_by_airport.values()),
        "flights_tomorrow": tomorrow,
        "waiting": statuses.get("OFFERED", 0),
        "with_agent": statuses.get("CONTACT", 0),
        "today_by_airport": today_by_airport,
    }


def load_demo(conn: psycopg.Connection, now: datetime, lang: str = "en", q: str = "") -> dict:
    """Everything the page shows, read in ONE short read-only transaction (the connection must be idle).
    q is the search text: only the flight list is filtered by it; the tiles, the map and the cases are not."""
    conn.read_only = True
    text = q.strip()
    search = parse_search(text) if text else None
    try:
        flights = list_flights(conn, now, lang=lang, search=search)
        flights += list_flights(conn, now, "return", lang, search)
        summary = load_summary(conn, now)
        case_rows = conn.execute(CASES_QUERY, (MAX_ROWS,)).fetchall()
    finally:
        conn.rollback()  # ends the read; nothing was written
    base_url = get_settings().public_base_url
    cases = [
        {
            "id": case_id,
            "status": status,
            "chip": STATUS_CHIPS.get(status, ""),
            "flight_number": flight_number,
            "link": _link(token, base_url),
        }
        for case_id, status, token, flight_number in case_rows
    ]
    tiles = [
        (summary["flights_today"], texts.t("demo.tile.today", lang)),
        (summary["flights_tomorrow"], texts.t("demo.tile.tomorrow", lang)),
        (summary["waiting"], texts.t("demo.tile.waiting", lang)),
        (summary["with_agent"], texts.t("demo.tile.agent", lang)),
    ]
    return {
        "days": group_by_day(flights, now, lang, searching=search is not None),
        "tiles": tiles,
        "map": route_map.build_map(summary["today_by_airport"], lang),
        "cases": cases,
        "time_changes": {minutes: texts.t(f"demo.time.{minutes}", lang) for minutes in TIME_CHANGES},
        "timer_shifts": {minutes: texts.t(f"demo.timer.{minutes}", lang) for minutes in TIMER_SHIFTS},
        "local": _is_local(),
        "form_token": form_token(),
        "lang": lang,
        "q": text[:MAX_SEARCH],  # what the search box shows again (the search itself used the whole text)
        "searching": search is not None,
    }


def _is_local() -> bool:
    return get_settings().app_env == "local"


def _basic_password(header: str) -> bytes | None:
    """The password of an "Authorization: Basic ..." header, or None when the header is not one."""
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        _, colon, password = base64.b64decode(encoded, validate=True).partition(b":")
    except ValueError:
        return None
    return password if colon else None


def check_demo_access(request: Request) -> HTMLResponse | None:
    """None = go on. Otherwise the answer to send instead. Nothing about the password is ever logged."""
    if _is_local():
        return None
    lang = lang_of(request.query_params.get("lang"))
    key = get_settings().demo_key
    if key is None:
        return render_page(NOT_HERE, lang)
    password = _basic_password(request.headers.get("authorization", ""))
    # compare_digest takes the same time for every wrong value, so the key cannot be guessed from timing.
    if password is None or not hmac.compare_digest(password, key.get_secret_value().encode()):
        response = render_page(LOGIN, lang)
        response.headers.update(PASSWORD_HEADERS)
        return response
    return None


def form_token() -> str | None:
    """The hidden value of every demo form outside local: only a page that we served knows it.
    It is derived from DEMO_KEY, so it needs no storage and survives a restart. None under local."""
    key = get_settings().demo_key
    if _is_local() or key is None:
        return None
    return hmac.new(key.get_secret_value().encode(), b"demo-form", hashlib.sha256).hexdigest()


def _has_form_token(body: bytes) -> bool:
    expected = form_token()
    if expected is None:
        return True  # local: no token
    values = parse_qs(body.decode("utf-8", errors="replace")).get("form_token", [])
    # Compared as bytes: compare_digest refuses text that is not ASCII.
    return len(values) == 1 and hmac.compare_digest(values[0].encode(), expected.encode())


@router.get("/demo", response_class=HTMLResponse)
def demo_page(
    request: Request,
    conn: psycopg.Connection = Depends(get_db),
    now: datetime = Depends(get_now),
):
    refused = check_demo_access(request)
    if refused is not None:
        return refused
    lang = lang_of(request.query_params.get("lang"))
    context = load_demo(conn, now, lang, request.query_params.get("q", ""))
    context["switch"] = True  # the page has a link to the other language (base.html)
    return render_page(Page(200, "demo.html", context), lang)


class CancelFailed(Exception):
    """suppliers-sim did not report a cancellation. The message never has a URL, a body or a key."""


def _z(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def send_to_airline(client: httpx2.Client, flight: dict, request_id: str, minutes: int | None = None) -> str:
    """Ask suppliers-sim, as the airline, to cancel the flight (minutes None) or to change its departure time.
    Returns what trips-service answered to it."""
    body = {
        "flight_number": flight["flight_number"],
        "direction": flight["direction"],
        "scheduled_time": _z(flight["scheduled_time"]),
    }
    path = "/airline/cancellations"
    if minutes is not None:
        path = "/airline/delays"
        body["new_time"] = _z(flight["scheduled_time"] + timedelta(minutes=minutes))
    try:
        response = client.post(path, json=body, headers={"X-Request-ID": request_id})
    except httpx2.HTTPError as exc:
        # "from None": the chained error can carry the URL.
        raise CancelFailed(f"suppliers-sim did not answer ({type(exc).__name__})") from None
    if response.status_code != 200:
        raise CancelFailed(f"suppliers-sim answered status {response.status_code}")
    try:
        answer = response.json()["trips_answer"]
    except (ValueError, KeyError, TypeError):
        answer = None
    if answer not in TRIPS_ANSWERS:
        raise CancelFailed("suppliers-sim gave an answer we do not understand")
    return answer


def change_flight(
    conn: psycopg.Connection, client: httpx2.Client, flight_id: int, now: datetime, minutes: int | None = None
) -> Page | None:
    """None = the cancellation or time change went through (answer 303), a Page = refused or failed."""
    conn.read_only = True
    try:
        flights = list_flights(conn, now) + list_flights(conn, now, "return")  # the same two tables as the page
    finally:
        conn.rollback()  # no transaction stays open during the HTTP call below
    flight = next((f for f in flights if f["id"] == flight_id), None)
    if flight is None:
        return NOT_HERE
    action = "cancel" if minutes is None else "delay"
    try:
        result = send_to_airline(client, flight, str(uuid.uuid4()), minutes)
    except CancelFailed as exc:
        log.warning("demo %s flight=%s result=failed: %s", action, flight_id, exc)
        return FAILED
    log.info("demo %s flight=%s result=%s", action, flight_id, result)
    return None


def parse_minutes(body: bytes) -> int | None:
    """One of the four allowed values, or None."""
    values = parse_qs(body.decode("utf-8", errors="replace")).get("minutes", [])
    return next((m for m in TIME_CHANGES if values == [str(m)]), None)


def run_timers_at(conn, suppliers, agent, key: str, moment: datetime, base_url: str, shift: int) -> Page | None:
    """The choice retries, then the timers, at `moment`. None = done; a Page = it failed (the message has no detail)."""
    try:
        retry_choices(conn, agent, key, moment)
        run_timers(conn, suppliers, moment, base_url)
    except Exception as exc:  # the page must answer; only the class name is logged
        log.warning("demo timers shift=%s result=failed: %s", shift, type(exc).__name__)
        return FAILED
    log.info("demo timers shift=%s result=done", shift)
    return None


def parse_shift(body: bytes) -> int | None:
    """One of the three allowed values, or None."""
    values = parse_qs(body.decode("utf-8", errors="replace")).get("shift", [])
    return next((m for m in TIMER_SHIFTS if values == [str(m)]), None)


@router.post("/demo/timers")
async def demo_timers(
    request: Request,
    conn: psycopg.Connection = Depends(get_db),
    now: datetime = Depends(get_now),
    suppliers: httpx2.Client = Depends(get_demo_client),
    agent: httpx2.Client = Depends(get_agent_client),
):
    """Run the timers as if it were now + the chosen shift. Protected, same-site only, three values only."""
    denied = check_demo_access(request)
    if denied is not None:
        return denied  # nothing is read, nothing runs
    lang = lang_of(request.query_params.get("lang"))
    site = request.headers.get("sec-fetch-site")
    if site is not None and site != "same-origin":
        return render_page(FORBIDDEN, lang)
    body = await read_form(request)
    if body is not None and not _has_form_token(body):
        return render_page(FORBIDDEN, lang)
    shift = None if body is None else parse_shift(body)
    if shift is None:
        return render_page(NOT_HERE, lang)
    key = get_settings().internal_key.get_secret_value()
    base_url = get_settings().public_base_url
    moment = now + timedelta(minutes=shift)
    refused = await run_in_threadpool(run_timers_at, conn, suppliers, agent, key, moment, base_url, shift)
    if refused is not None:
        return render_page(refused, lang)
    return RedirectResponse(page_url("/demo", lang), status_code=303, headers=PAGE_HEADERS)


async def _act(request: Request, conn, now: datetime, client: httpx2.Client, *, time_change: bool):
    """The two buttons: the same checks, then the airline call."""
    denied = check_demo_access(request)
    if denied is not None:
        return denied  # nothing is read, nothing is sent
    lang = lang_of(request.query_params.get("lang"))
    # A page of another site could post a form to this address. Browsers say where the request came from.
    # curl sends no such header, so a missing header is allowed.
    site = request.headers.get("sec-fetch-site")
    if site is not None and site != "same-origin":
        return render_page(FORBIDDEN, lang)
    body = await read_form(request)
    if body is not None and not _has_form_token(body):
        return render_page(FORBIDDEN, lang)
    flight_id = None if body is None else parse_id_field(body, "flight_id")
    minutes = parse_minutes(body) if time_change and body is not None else None
    if flight_id is None or (time_change and minutes is None):
        return render_page(NOT_HERE, lang)
    # The blocking calls run in the thread pool, not in the event loop: suppliers-sim calls our webhook
    # while this request waits, and that webhook must be served meanwhile.
    refused = await run_in_threadpool(change_flight, conn, client, flight_id, now, minutes)
    if refused is not None:
        return render_page(refused, lang)
    return RedirectResponse(page_url("/demo", lang), status_code=303, headers=PAGE_HEADERS)


@router.post("/demo/cancel")
async def demo_cancel(
    request: Request,
    conn: psycopg.Connection = Depends(get_db),
    now: datetime = Depends(get_now),
    client: httpx2.Client = Depends(get_demo_client),
):
    return await _act(request, conn, now, client, time_change=False)


@router.post("/demo/delay")
async def demo_delay(
    request: Request,
    conn: psycopg.Connection = Depends(get_db),
    now: datetime = Depends(get_now),
    client: httpx2.Client = Depends(get_demo_client),
):
    return await _act(request, conn, now, client, time_change=True)
