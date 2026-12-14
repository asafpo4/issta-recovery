"""Slice C: the notification is also sent as HTML, with the logo inline. The stored text stays the plain part."""

import base64
import json
import logging

import pytest
from botocore.awsrequest import AWSResponse
from botocore.exceptions import ClientError

from app import email
from app.email_html import LOGO_BYTES, LOGO_CID, build_html, email_view
from app.pages import TEMPLATES_DIR
from tests.test_email import (  # noqa: F401  (fake_aws_keys is a fixture)
    ADDRESS,
    FakeSes,
    Raw,
    add_notification,
    fake_aws_keys,
    run,
    ses_settings,
    state,
)

TOKEN = "A" * 43
LINK = f"https://trips.example.invalid/offers/{TOKEN}"
RIGHTS = [
    "About your rights",
    "Your flight was cancelled by the airline.",
    "You may choose a refund of your ticket or a replacement flight (section 6(a)(2)).",
]
FLIGHT = "Flight 6H 801, Ben Gurion to ATH, 2026-12-21 17:00 (Israel time). Compensation: 1,200.00 NIS."
BODY = "\n".join(
    [
        "Your flight was cancelled.",
        "We are holding these alternatives for you:",
        f"- {FLIGHT}",
        "Refund: 3,060.00 NIS. Compensation with the refund: 1,200.00 NIS.",
        "",
        *RIGHTS,
        "",
        f"Choose here: {LINK}",
        f"עברית (Hebrew): {LINK}?lang=he",
    ]
)


def kinds(view):
    return [block["kind"] for block in view["blocks"]]


# ---------- the view of a stored body ----------


def test_the_first_line_is_the_headline_and_the_rest_keeps_its_order():
    view = email_view(BODY)

    assert view["headline"] == "Your flight was cancelled."
    assert kinds(view) == ["text", "row", "text", "text", "button", "small_link"]


def test_the_rights_paragraph_is_one_block_word_for_word():
    assert {"kind": "text", "lines": RIGHTS} in email_view(BODY)["blocks"]


def test_the_link_lines_become_one_button_and_one_small_link():
    blocks = email_view(BODY)["blocks"]

    assert {"kind": "button", "label": "Choose here", "url": LINK} in blocks
    assert {"kind": "small_link", "label": "עברית (Hebrew)", "url": f"{LINK}?lang=he"} in blocks


@pytest.mark.parametrize(
    "line",
    [
        "See: https://elsewhere.example.invalid/page",
        "Choose here: https://trips.example.invalid/offers/short-token",
        f"Choose here: javascript:alert(1)//offers/{TOKEN}",
        f"Choose here: {LINK}/extra",
    ],
)
def test_only_an_offer_link_is_made_into_a_link(line):
    view = email_view(f"Your flight was cancelled.\n{line}")

    assert view["blocks"] == [{"kind": "text", "lines": [line]}]
    assert "<a " not in build_html(f"Your flight was cancelled.\n{line}")


# ---------- the HTML ----------


def test_every_line_of_the_body_is_in_the_html():
    html = build_html(BODY)

    for line in ["Your flight was cancelled.", FLIGHT, *RIGHTS]:
        assert line in html, line
    assert f'href="{LINK}"' in html and f'href="{LINK}?lang=he"' in html
    assert html.count(">Choose here</a>") == 1


def test_the_body_is_escaped():
    html = build_html('<script>x</script>\n- a "quote" & <b>\n\n<img src=x>')

    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "<b>" not in html and "&amp;" in html and "&#34;quote&#34;" in html
    assert "<img src=x>" not in html


def test_the_logo_is_the_inline_attachment_and_nothing_else_is_loaded():
    html = build_html(BODY)

    assert f'src="cid:{LOGO_CID}"' in html and 'alt="Issta"' in html
    assert html.count("<img") == 1
    for needle in ("<script", "<link", "<style", "url(", "@import"):
        assert needle not in html, needle
    assert "Course project demo" in html
    assert LOGO_BYTES == (TEMPLATES_DIR / "logo.png").read_bytes()


def test_an_old_body_without_links_still_renders():
    html = build_html("We could not prepare an offer for you.")

    assert "We could not prepare an offer for you." in html


def test_the_preview_can_give_the_logo_as_a_data_uri():
    assert 'src="data:image/png;base64,xx"' in build_html(BODY, logo_src="data:image/png;base64,xx")


# ---------- sending ----------


def rejection(code="BadRequestException", status=400):
    return ClientError(
        {"Error": {"Code": code, "Message": f"no {ADDRESS}"}, "ResponseMetadata": {"HTTPStatusCode": status}},
        "SendEmail",
    )


def test_the_email_has_the_stored_text_the_html_and_the_inline_logo(db):
    new = add_notification(db, body=BODY)
    ses = FakeSes()

    run(db, ses)

    [call] = ses.calls
    simple = call["Content"]["Simple"]
    assert simple["Body"]["Text"] == {"Data": BODY, "Charset": "UTF-8"}
    assert simple["Body"]["Html"] == {"Data": build_html(BODY), "Charset": "UTF-8"}
    assert simple["Attachments"] == [
        {
            "FileName": "logo.png",
            "ContentType": "image/png",
            "ContentDisposition": "INLINE",
            "ContentId": LOGO_CID,
            "ContentTransferEncoding": "BASE64",
            "RawContent": LOGO_BYTES,
        }
    ]
    assert state(db, new) == ("SENT", 1)


@pytest.mark.parametrize("code", ["BadRequestException", "MessageRejected", "AccessDeniedException"])
def test_a_rejected_html_email_is_sent_once_as_plain_text(db, caplog, code):
    new = add_notification(db, body=BODY)
    ses = FakeSes(rejection(code))

    with caplog.at_level(logging.DEBUG, logger="app.email"):
        run(db, ses)

    assert len(ses.calls) == 2
    plain = ses.calls[1]["Content"]["Simple"]
    assert plain["Body"] == {"Text": {"Data": BODY, "Charset": "UTF-8"}}
    assert "Attachments" not in plain
    assert state(db, new) == ("SENT", 1)
    assert [(r.levelname, r.getMessage()) for r in caplog.records if r.name == "app.email"] == [
        ("WARNING", f"email of notification {new}: HTML rejected (ClientError), sending plain text"),
        ("INFO", f"email of notification {new}: SENT"),
    ]
    assert ADDRESS not in caplog.text and TOKEN not in caplog.text


@pytest.mark.parametrize(
    "error",
    [rejection("TooManyRequestsException", 429), rejection("Throttling"), rejection("InternalFailure", 500)],
    ids=["429", "throttling", "500"],
)
def test_a_temporary_error_is_retried_with_html_not_downgraded(db, error):
    new = add_notification(db, body=BODY)
    ses = FakeSes(error)

    run(db, ses)
    assert len(ses.calls) == 1 and state(db, new) == ("RETRY", 1)

    run(db, ses)
    assert "Html" in ses.calls[1]["Content"]["Simple"]["Body"]
    assert state(db, new) == ("SENT", 2)


def test_when_the_plain_text_is_rejected_too_the_usual_retry_applies(db):
    new = add_notification(db, body=BODY)
    ses = FakeSes(rejection(), rejection())

    run(db, ses)

    assert len(ses.calls) == 2
    assert state(db, new) == ("RETRY", 1)


def test_the_real_client_accepts_the_request_with_the_attachment(db, fake_aws_keys):
    new = add_notification(db, body=BODY)
    client = email.make_ses_client(ses_settings())
    sent = []

    def answer(request, **kwargs):  # replaces the network: botocore uses this instead of sending
        sent.append(json.loads(request.body))
        return AWSResponse(request.url, 200, {}, Raw(b'{"MessageId": "m-1"}'))

    client.meta.events.register("before-send", answer)

    run(db, client)

    [request] = sent
    [attachment] = request["Content"]["Simple"]["Attachments"]
    assert attachment["ContentId"] == LOGO_CID and attachment["ContentDisposition"] == "INLINE"
    assert attachment["ContentTransferEncoding"] == "BASE64"
    # boto3 puts the bytes into the JSON request as base64 itself: we hand it the raw PNG, not encoded twice.
    assert base64.b64decode(attachment["RawContent"]) == LOGO_BYTES
    assert state(db, new) == ("SENT", 1)
