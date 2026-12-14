"""The traveler's offer page: GET /offers/{token} (read-only) and the choice: POST /offers/{token}/choose.

The token in the link is a bearer secret: whoever has it sees the page. So the page has no name and no
email, it is never cached, it sends no Referer, and the access log never shows the token.

The page is in English, or in Hebrew with ?lang=he (slice 1b-1). The language is in the query only: no cookie.
"""

import base64
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs

import httpx2
import psycopg
from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from app import texts
from app.agent import get_agent_client
from app.choice import finish_choice
from app.config import get_settings
from app.feed import CANCELLED, DELAY_5H
from app.ical import build_ics
from app.internal import get_now
from app.messages import DELAY_5H_RIGHTS, KEEP_FLIGHT, format_time
from app.texts import lang_of, ltr, page_url, t
from app.webhooks import get_db

router = APIRouter(tags=["pages"])

TEMPLATES_DIR = Path(__file__).with_name("templates")
# autoescape=True: every {{ value }} is HTML-escaped. StrictUndefined: a typo in a template is an error, not an empty string.
ENV = Environment(loader=FileSystemLoader(TEMPLATES_DIR), autoescape=True, undefined=StrictUndefined)
# The shared CSS is our own file, read once. base.html puts it inline in every page: the CSP allows inline style
# only, so a second file would need a new route and a new CSP.
ENV.globals["ui_css"] = (TEMPLATES_DIR / "ui.css").read_text(encoding="utf-8")
# The logo is put INTO the page as a data: URI (read once, like the CSS), so no second request is needed.
# That is why the CSP below allows img-src data: and nothing else new.
LOGO_DATA_URI = "data:image/png;base64," + base64.b64encode((TEMPLATES_DIR / "logo.png").read_bytes()).decode("ascii")
ENV.globals["logo_src"] = LOGO_DATA_URI

# secrets.token_urlsafe(32) gives exactly 43 characters from this alphabet. Anything else cannot be a token.
TOKEN_SHAPE = re.compile(r"[A-Za-z0-9_-]{43}")

# Headers on every page, also the 404 and 410. The CSP allows the page's own style and a form to this site (5.2).
PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Robots-Tag": "noindex",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; form-action 'self'; frame-ancestors 'none'",
}

# ONE statement, so the page sees one snapshot: the case, its booking, and every offer with its flight.
# A case with no offers gives one row with NULLs in the offer columns.
PAGE_QUERY = """
    SELECT c.status, c.token_expires_at, c.chosen_offer_id, b.status,
           o.id, o.kind, f.flight_number, f.direction, f.airport_code, f.scheduled_time,
           o.refund_amount, o.compensation_amount, o.expires_at, c.explanation, d.type, d.new_time,
           o.half_compensation, o.hotel, c.hotel_failed,
           df.flight_number, df.direction, df.scheduled_time, s.leg, c.id
    FROM case_ c
    JOIN booking b ON b.id = c.booking_id
    JOIN disruption d ON d.id = c.disruption_id
    JOIN flight df ON df.id = d.flight_id
    LEFT JOIN segment s ON s.booking_id = c.booking_id AND s.flight_id = d.flight_id
    LEFT JOIN offer o ON o.case_id = c.id
    LEFT JOIN flight f ON f.id = o.flight_id
    WHERE c.token = %s
    ORDER BY o.id
"""


@dataclass(frozen=True)
class Page:
    status: int
    template: str
    context: dict = field(default_factory=dict)


# The title and the text of a message page are text keys (texts.py), so each one has its Hebrew.
NOT_FOUND = Page(404, "message.html", {"title_key": "error.not_found.title", "text_key": "error.not_found.text"})
EXPIRED = Page(410, "message.html", {"title_key": "error.expired.title", "text_key": "error.expired.text"})
UNAVAILABLE = Page(
    410, "message.html", {"title_key": "error.unavailable.title", "text_key": "error.unavailable.text"}
)
ALREADY_CHOSE_OTHER = Page(
    409, "message.html", {"title_key": "error.already.title", "text_key": "error.already.text"}
)
HOLD_ENDED = Page(
    409, "message.html", {"title_key": "error.hold_ended.title", "text_key": "error.hold_ended.text"}
)


def _offer_view(row, now: datetime, lang: str = "en") -> dict:
    """One offer row as text for the template, in the page's language. Times are Israel time, money has two decimals."""
    offer_id, kind, number, direction, airport, scheduled, refund, compensation, expires = row[4:13]
    if kind == "REFUND":
        return {
            "id": offer_id,
            "kind": kind,
            "amount": texts.money(refund, lang),
            "compensation": texts.money_or_none(compensation, lang),
            "valid_until": format_time(expires),
            "hotel": texts.hotel_text(row[17], lang),
        }
    return {
        "id": offer_id,
        "kind": kind,
        "flight_number": number,
        "direction": direction,  # D or A: the page says "Departs" or "Arrives in Israel"
        "route": texts.route(direction, airport, lang),
        "departs": format_time(scheduled),
        "compensation": texts.compensation(compensation, row[16], lang),
        "held_until": format_time(expires),
        "held": expires > now,  # a hold can end before the token does
        "time_left": texts.time_left(expires - now, lang) if expires > now else None,  # static, no script
        "hotel": texts.hotel_text(row[17], lang),
        # A delay of 8h or more: this offer is the traveler's own flight at its new time.
        "own_flight": row[14] == CANCELLED and (number, direction, scheduled) == (row[19], row[20], row[15]),
    }


def _hebrew_rights(rows: list, delayed: bool) -> str | None:
    """The fixed Hebrew rights text of the case, from its situation, or None when the English page has no block.

    The situation is the same as agent-service law.situation_of: the leg of the booking's segment on the disrupted
    flight, whether an alternative was offered, and whether ANY offer has a compensation above 0. The stored
    explanation is not used: it is English, and may be model text."""
    if delayed:
        return texts.rights_text("he", delayed=True)
    leg = rows[0][22]  # the same on every row of the case
    if not rows[0][13] or leg is None:
        return None  # no stored explanation: the English page has no block either; no leg: we do not guess
    offers = [row for row in rows if row[4] is not None]
    situation = texts.Situation(
        leg=leg,
        has_alternatives=any(row[5] == "ALTERNATIVE" for row in offers),
        compensation_owed=any(row[11] > 0 for row in offers),
    )
    return texts.rights_text("he", situation)


def recommended_id(alternatives: list[dict]) -> int | None:
    """The offer id that gets the "suggested" chip: the first HELD alternative, and only when 2 or more are held.

    The offers are stored in the order of the allocation plan (first choice, then second) and listed by id, so the
    first held one is the plan's best one that can still be chosen. The refund is never an alternative."""
    held = [a for a in alternatives if a["held"]]
    return held[0]["id"] if len(held) >= 2 else None


def build_page(conn: psycopg.Connection, token: str, now: datetime, lang: str = "en") -> Page:
    """Decide what the page says, in `lang`. Reads only: the connection is set read-only, so a write would fail.

    The connection must have no open transaction. It stays read-only afterwards.
    """
    # 1. A string that cannot be a token needs no lookup.
    if not TOKEN_SHAPE.fullmatch(token):
        return NOT_FOUND
    conn.read_only = True
    rows = conn.execute(PAGE_QUERY, (token,)).fetchall()
    conn.rollback()  # ends the read; nothing was written
    if not rows:
        return NOT_FOUND
    case_status, token_expires_at, chosen_offer_id, booking_status = rows[0][:4]
    offers = [_offer_view(row, now, lang) for row in rows if row[4] is not None]
    if case_status == "CONTACT":
        # The case gave up on its alternatives, whatever their hold time says. Only the refund is left.
        for offer in offers:
            offer["held"] = False
    delayed = rows[0][14] == DELAY_5H
    # "You can choose to fly on it" only while that offer can really be chosen.
    late_by = None
    if any(o["kind"] == "ALTERNATIVE" and o["own_flight"] and o["held"] for o in offers):
        late_by = texts.duration(rows[0][15] - rows[0][21], lang)

    # 2. A finished choice is always shown, even after the token expired or the booking changed.
    if case_status in ("CHOSEN", "DONE"):
        chosen = next((o for o in offers if o["id"] == chosen_offer_id), None)
        hotel_contact = t("hotel_contact", lang) if rows[0][18] else None
        if chosen and hotel_contact:
            chosen["hotel"] = ""  # the change was not made, so do not describe it
        return Page(200, "chosen.html", {"done": case_status == "DONE", "chosen": chosen, "token": token,
                                         "delayed": delayed, "hotel_contact": hotel_contact})

    # 3. Only OFFERED, and CONTACT with offers (a refund-only case), have an offers page.
    if case_status not in ("OFFERED", "CONTACT") or not offers:
        return NOT_FOUND
    if booking_status != "ACTIVE":
        return UNAVAILABLE
    if token_expires_at <= now:
        return EXPIRED
    alternatives = [o for o in offers if o["kind"] == "ALTERNATIVE"]
    return Page(
        200,
        "offers.html",
        {
            "token": token,
            "alternatives": alternatives,
            "recommended_id": recommended_id(alternatives),
            "refund": next((o for o in offers if o["kind"] == "REFUND"), None),
            # The rights text of the case, or None. The template escapes it. A delay uses the fixed 7(b) rights.
            "explanation": "\n".join([*DELAY_5H_RIGHTS, KEEP_FLIGHT]) if delayed else rows[0][13],
            # Hebrew mode shows this fixed text and never the stored explanation. English mode: None, unchanged.
            "rights_text": _hebrew_rights(rows, delayed) if lang == "he" else None,
            "delayed": delayed,
            "late_by": late_by,
            "new_time": format_time(rows[0][15]) if delayed else None,
        },
    )


def render(template: str, context: dict) -> str:
    """The HTML of one template, in the language of context['lang'] (English unless it is 'he').

    Pure: no settings, no request. The server and the preview script both call it, so the preview shows exactly
    what the server renders. A context with a 'token' is a traveler page: it gets the language switch.
    """
    lang = lang_of(context.get("lang"))
    switch_href = None
    if context.get("traveler") or context.get("switch"):  # the demo page has the switch too (slice 3)
        # The same page in the other language, as a query only, so the page never shows its token again.
        # A refused POST page is not a traveler page here (no switch): its form action keeps the language.
        other = "en" if lang == "he" else "he"
        switch_href = f"?lang={other}"
    values = {
        **context,
        "lang": lang,
        "text_dir": "rtl" if lang == "he" else "ltr",
        "switch_href": switch_href,
        "recommended_id": context.get("recommended_id"),  # a page without a chip passes nothing
        "rights_text": context.get("rights_text"),  # the Hebrew rights block; a page without one passes nothing
        "t": lambda key, **v: t(key, lang, **v),
        "ltr": lambda value: ltr(value, lang),
        "url": lambda path: page_url(path, lang),
    }
    return ENV.get_template(template).render(**values)


def render_page(page: Page, lang: str = "en", token: str | None = None, from_post: bool = False) -> HTMLResponse:
    # demo_back: the traveler pages link back to the demo page, under local only (step 10.5). Outside local it is False.
    context = {**page.context, "demo_back": get_settings().app_env == "local", "lang": lang}
    if token is not None:
        context["token"] = token
        # A GET traveler page gets the language switch. A refused POST gets none: the page must not show the
        # token again (the old rule for error pages), and the traveler can switch from the offers page.
        context["traveler"] = not from_post
    return HTMLResponse(render(page.template, context), status_code=page.status, headers=PAGE_HEADERS)


@router.get("/offers/{token}", response_class=HTMLResponse)
def offer_page(
    token: str, request: Request, conn: psycopg.Connection = Depends(get_db), now: datetime = Depends(get_now)
):
    lang = lang_of(request.query_params.get("lang"))
    return render_page(build_page(conn, token, now, lang), lang, token)


# ---------- the choice ----------

# FOR UPDATE OF c locks the case row until the transaction ends, so two requests for one case run one after the other.
CHOOSE_QUERY = """
    SELECT c.id, c.status, c.token_expires_at, c.chosen_offer_id, b.status
    FROM case_ c
    JOIN booking b ON b.id = c.booking_id
    WHERE c.token = %s
    FOR UPDATE OF c
"""
MAX_FORM_BYTES = 1000  # the form has one short field: a longer body is not ours
OFFER_ID_SHAPE = re.compile(r"[0-9]{1,18}")  # ASCII digits only: no sign, no spaces, no other scripts


def parse_id_field(body: bytes, name: str) -> int | None:
    """The whole number in field `name` of a form body, or None when it is missing, repeated, or not a positive id."""
    if len(body) > MAX_FORM_BYTES:
        return None
    values = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True).get(name, [])
    if len(values) != 1 or not OFFER_ID_SHAPE.fullmatch(values[0]):
        return None
    return int(values[0]) or None  # 0 is not an id


def parse_offer_id(body: bytes) -> int | None:
    """The offer_id of a form body, or None when it is missing, repeated, or not a positive whole number."""
    return parse_id_field(body, "offer_id")


def _choose(conn: psycopg.Connection, token: str, offer_id: int, now: datetime) -> int | Page:
    """The checks and the write. Returns the case id when the choice is stored (or already was), else the error page."""
    # (a) the token exists. The case row is now locked.
    row = conn.execute(CHOOSE_QUERY, (token,)).fetchone()
    if row is None:
        return NOT_FOUND
    case_id, status, token_expires_at, chosen_offer_id, booking_status = row

    # (b) already chosen: the same offer is an answer, not an error (a double click, a retry).
    # This comes BEFORE the booking and expiry checks, so a repeat still works after they changed.
    if status in ("CHOSEN", "DONE"):
        return case_id if offer_id == chosen_offer_id else ALREADY_CHOSE_OTHER

    # (c) the case must have a page: OFFERED, or CONTACT (it has a token: we found it by the token).
    if status not in ("OFFERED", "CONTACT"):
        return NOT_FOUND
    # (d) the booking, (e) the token expiry.
    if booking_status != "ACTIVE":
        return UNAVAILABLE
    if token_expires_at <= now:
        return EXPIRED

    # (f) the offer belongs to this case, (g) an alternative must still be held. The refund is always allowed here.
    offer = conn.execute(
        "SELECT kind, expires_at FROM offer WHERE id = %s AND case_id = %s", (offer_id, case_id)
    ).fetchone()
    if offer is None:
        return NOT_FOUND
    kind, offer_expires_at = offer
    if kind == "ALTERNATIVE" and (status == "CONTACT" or offer_expires_at <= now):
        return HOLD_ENDED

    conn.execute(
        "UPDATE case_ SET status = 'CHOSEN', chosen_offer_id = %s, chosen_at = %s WHERE id = %s",
        (offer_id, now, case_id),
    )
    return case_id


def choose_offer(conn: psycopg.Connection, token: str, offer_id: int, now: datetime) -> int | Page:
    """Store the choice in ONE transaction. A case id = stored (or it was already), a Page = refused, nothing written.

    The caller passes a connection with no open transaction. No other service is called here:
    choice.py runs the saga afterwards, outside this transaction.
    """
    try:
        result = _choose(conn, token, offer_id, now)
    except BaseException:
        conn.rollback()
        raise
    if isinstance(result, int):
        conn.commit()  # a new choice is stored; a repeat of the same choice writes nothing, the commit frees the lock
    else:
        conn.rollback()
    return result


def choose_and_finish(
    conn: psycopg.Connection, agent: httpx2.Client, key: str, token: str, offer_id: int, now: datetime
) -> Page | None:
    """Store the choice, then run it. None = answer 303 to the page (which shows CHOSEN or DONE), a Page = refused."""
    result = choose_offer(conn, token, offer_id, now)
    if isinstance(result, Page):
        return result
    # Every outcome is the same answer: the page shows DONE, still CHOSEN, or the offers left after a failed choice.
    finish_choice(conn, agent, key, result, now)
    return None


async def read_form(request: Request) -> bytes | None:
    """The body of the form, or None when it is too big. Never reads more than MAX_FORM_BYTES + 1 bytes."""
    length = request.headers.get("content-length")
    if length is not None and (not (length.isascii() and length.isdigit()) or int(length) > MAX_FORM_BYTES):
        return None  # refused without reading the body
    # No Content-Length (a chunked body) is allowed, but the read is capped all the same.
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_FORM_BYTES:
            return None
    return body


@router.post("/offers/{token}/choose")
async def choose_page(
    token: str,
    request: Request,
    conn: psycopg.Connection = Depends(get_db),
    now: datetime = Depends(get_now),
    agent: httpx2.Client = Depends(get_agent_client),
):
    # No cookie and no CSRF token on purpose: the secret in the path IS the authorization. A page on another
    # site cannot know the path, so it cannot send this request. The choice is a POST, never a GET,
    # because mail scanners and link previews open every link they find.
    # The form is read by hand (no python-multipart): a bad body must be our 404 page, not a JSON 422.
    lang = lang_of(request.query_params.get("lang"))
    body = await read_form(request)
    offer_id = None if body is None else parse_offer_id(body)
    if offer_id is None or not TOKEN_SHAPE.fullmatch(token):
        return render_page(NOT_FOUND, lang, token, from_post=True)  # no lookup, no write
    key = get_settings().internal_key.get_secret_value()
    refused = await run_in_threadpool(choose_and_finish, conn, agent, key, token, offer_id, now)
    if refused is not None:
        return render_page(refused, lang, token, from_post=True)
    # 303: the browser follows with a GET, so a refresh of the page does not send the form again.
    # The language stays in the link, so the page after the choice is in the same language.
    return RedirectResponse(page_url(f"/offers/{token}", lang), status_code=303, headers=PAGE_HEADERS)


# ---------- the confirm page ----------


def build_confirm(conn: psycopg.Connection, token: str, offer_id: int | None, now: datetime, lang: str) -> Page | None:
    """The page before the choice. Reads only, and gives the SAME refusals as _choose, in the same order.

    None means the choice was already made (the caller redirects to the offers page)."""
    if offer_id is None or not TOKEN_SHAPE.fullmatch(token):
        return NOT_FOUND  # like the POST: no lookup
    conn.read_only = True
    rows = conn.execute(PAGE_QUERY, (token,)).fetchall()
    conn.rollback()  # ends the read; nothing was written
    if not rows:
        return NOT_FOUND
    status, token_expires_at, chosen_offer_id, booking_status = rows[0][:4]
    # (b) already chosen: the same offer shows the result, another one is refused.
    if status in ("CHOSEN", "DONE"):
        return None if offer_id == chosen_offer_id else ALREADY_CHOSE_OTHER
    if status not in ("OFFERED", "CONTACT"):
        return NOT_FOUND
    if booking_status != "ACTIVE":
        return UNAVAILABLE
    if token_expires_at <= now:
        return EXPIRED
    offer = next((_offer_view(row, now, lang) for row in rows if row[4] == offer_id), None)
    if offer is None:
        return NOT_FOUND  # an offer of another case, or one that does not exist
    if offer["kind"] == "ALTERNATIVE" and (status == "CONTACT" or not offer["held"]):
        return HOLD_ENDED
    return Page(200, "confirm.html", {"token": token, "offer": offer})


@router.get("/offers/{token}/confirm", response_class=HTMLResponse)
def confirm_page(
    token: str, request: Request, conn: psycopg.Connection = Depends(get_db), now: datetime = Depends(get_now)
):
    lang = lang_of(request.query_params.get("lang"))
    # The query is read like the POST body: exactly one whole positive number, else our 404 page.
    offer_id = parse_id_field(request.url.query.encode(), "offer")
    page = build_confirm(conn, token, offer_id, now, lang)
    if page is None:
        return RedirectResponse(page_url(f"/offers/{token}", lang), status_code=303, headers=PAGE_HEADERS)
    if page.status != 200:
        return render_page(page, lang, token, from_post=True)  # the refusals look like the POST's: no switch, no token
    return render_page(page, lang, token)


# ---------- the calendar file ----------

CALENDAR_HEADERS = {**PAGE_HEADERS, "Content-Disposition": 'attachment; filename="flight.ics"'}


def build_calendar(conn: psycopg.Connection, token: str, now: datetime) -> str | None:
    """The calendar file of a finished alternative, or None (the caller answers with the same 404 as a bad token).

    Allowed only when the case is DONE, its chosen offer is an alternative, and the token has not expired. Reads only."""
    if not TOKEN_SHAPE.fullmatch(token):
        return None
    conn.read_only = True
    rows = conn.execute(PAGE_QUERY, (token,)).fetchall()
    conn.rollback()  # ends the read; nothing was written
    if not rows:
        return None
    status, token_expires_at, chosen_offer_id = rows[0][:3]
    if status != "DONE" or token_expires_at <= now:
        return None
    row = next((r for r in rows if r[4] is not None and r[4] == chosen_offer_id and r[5] == "ALTERNATIVE"), None)
    if row is None:
        return None
    number, direction, airport, scheduled = row[6:10]
    # The text is English in both languages: it is a calendar entry, not a page.
    summary = f"Flight {number} to {airport} (departs)" if direction == "D" else f"Flight {number} arrives in Israel"
    return build_ics(rows[0][23], summary, scheduled, now)


@router.get("/offers/{token}/calendar.ics")
def calendar_file(
    token: str, request: Request, conn: psycopg.Connection = Depends(get_db), now: datetime = Depends(get_now)
):
    text = build_calendar(conn, token, now)
    if text is None:
        lang = lang_of(request.query_params.get("lang"))
        return render_page(NOT_FOUND, lang, token, from_post=True)  # the 404 of a bad token: no switch, no token
    return Response(text.encode("utf-8"), media_type="text/calendar; charset=utf-8", headers=CALENDAR_HEADERS)


# ---------- keep the token out of the logs ----------

# The token is the part of the path after /offers/ (it stops at a slash, a query, a space or a quote).
TOKEN_IN_PATH = re.compile(r'/offers/[^\s/?#"]+')


def _hide(value):
    return TOKEN_IN_PATH.sub("/offers/<hidden>", value) if isinstance(value, str) else value


class HideOfferToken(logging.Filter):
    """Replaces the token in a log record. uvicorn's access log prints the request path in its arguments."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_hide(arg) for arg in record.args)
        record.msg = _hide(record.msg)
        return True  # never drops a record, only rewrites it


def install_log_filter() -> None:
    """Add the filter to uvicorn's access logger, once. (Running with --no-access-log also stops that log.)"""
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, HideOfferToken) for f in access.filters):
        access.addFilter(HideOfferToken())
