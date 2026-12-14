"""The one place that emails the notifications. The code that writes a notification does not send anything.

deliver_pending() handles every notification with no email_delivery row (or a row in RETRY):
1. Claim: in one transaction the row is written, as SENDING (to be emailed) or SKIPPED (stored only).
2. The SES call, with no transaction open.
3. The result is saved: SENT, RETRY or FAILED.

Never twice: SENDING is committed before the call and is never picked up again. So a crash during the call
can lose an email, but cannot send it twice.

The log has the notification id, the status and the error class. Never an address, a body, or the text of
an exception (SES puts addresses in its error messages).

Each email has two parts: the stored body as plain text, and an HTML layout of it with the logo inline. If SES
rejects that, the plain text alone is sent once: a rejected logo must never stop an email.
"""

import logging

import boto3
import psycopg
from botocore.client import BaseClient
from botocore.config import Config
from botocore.exceptions import ClientError, ConnectTimeoutError, EndpointConnectionError, NoCredentialsError

from app.config import Settings
from app.email_html import LOGO_BYTES, LOGO_CID, build_html

logger = logging.getLogger(__name__)

SUBJECT = "Issta: update about your trip"
MAX_ATTEMPTS = 3
# No retries inside boto3: it would send again after a timeout, when SES may already have the message.
CLIENT_CONFIG = Config(retries={"total_max_attempts": 1}, connect_timeout=5, read_timeout=10)

# The errors after which SES surely does not have the message: it answered with an error, or the request never
# left. Anything else (a read timeout, a closed connection, an unknown error) may have been sent.
NOT_SENT_ERRORS = (ClientError, EndpointConnectionError, ConnectTimeoutError, NoCredentialsError)

# SES answered "not now", not "not this email": the next pass tries the same HTML email again.
THROTTLING_CODES = {"Throttling", "ThrottlingException", "TooManyRequestsException"}

LOGO_ATTACHMENT = {
    "FileName": "logo.png",
    "ContentType": "image/png",
    "ContentDisposition": "INLINE",
    "ContentId": LOGO_CID,
    # Without this SES treats the bytes as 7-bit text, and the PNG arrives broken.
    "ContentTransferEncoding": "BASE64",
    "RawContent": LOGO_BYTES,
}

PENDING = """
    SELECT n.id FROM notification n
    LEFT JOIN email_delivery d ON d.notification_id = n.id
    WHERE d.notification_id IS NULL OR d.status = 'RETRY'
    ORDER BY n.id
"""
READ_ONE = """
    SELECT b.traveler_email, n.body FROM notification n
    JOIN case_ c ON c.id = n.case_id
    JOIN booking b ON b.id = c.booking_id
    WHERE n.id = %s
"""
# Returns no row when the notification was already claimed or finished, so only one caller sends it.
CLAIM = """
    INSERT INTO email_delivery AS d (notification_id, status, attempts) VALUES (%s, %s, %s)
    ON CONFLICT (notification_id) DO UPDATE
        SET status = EXCLUDED.status, attempts = d.attempts + EXCLUDED.attempts, updated_at = now()
        WHERE d.status = 'RETRY'
    RETURNING attempts
"""
SAVE = "UPDATE email_delivery SET status = %s, updated_at = now() WHERE notification_id = %s"


def make_ses_client(settings: Settings) -> BaseClient:
    # No keys: on the instance boto3 uses the role. Building the client makes no network call.
    return boto3.client("sesv2", region_name=settings.aws_region, config=CLIENT_CONFIG)


def _claim(
    conn: psycopg.Connection, notification_id: int, settings: Settings, client: BaseClient | None
) -> tuple[str, int] | None:
    """Commit what happens to this notification. Returns (body, attempt number) only when it must be sent now."""
    with conn.transaction():
        traveler_email, body = conn.execute(READ_ONE, (notification_id,)).fetchone()
        verified = (settings.ses_verified_to or "").strip().lower()
        send = (
            settings.email_mode == "ses"
            and client is not None
            and traveler_email.strip().lower() == verified
        )
        row = conn.execute(
            CLAIM, (notification_id, "SENDING" if send else "SKIPPED", 1 if send else 0)
        ).fetchone()
    return (body, row[0]) if send and row else None


def _utf8(data: str) -> dict:
    return {"Data": data, "Charset": "UTF-8"}


def _send_simple(client: BaseClient, address: str, parts: dict, **extra) -> None:
    """One SES call. parts is the body (Text, and maybe Html); extra holds the attachments."""
    client.send_email(
        FromEmailAddress=address,
        Destination={"ToAddresses": [address]},
        Content={"Simple": {"Subject": _utf8(SUBJECT), "Body": parts, **extra}},
    )


def _is_temporary(error: ClientError) -> bool:
    status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
    return status >= 500 or error.response.get("Error", {}).get("Code") in THROTTLING_CODES


def _send(client: BaseClient, address: str, body: str, notification_id: int) -> None:
    """The HTML email; the plain text alone when SES rejects the HTML one."""
    text = _utf8(body)
    try:
        parts = {"Text": text, "Html": _utf8(build_html(body))}
        _send_simple(client, address, parts, Attachments=[LOGO_ATTACHMENT])
    except ClientError as exc:
        if _is_temporary(exc):
            raise
        logger.warning(
            "email of notification %s: HTML rejected (%s), sending plain text", notification_id, type(exc).__name__
        )
        _send_simple(client, address, {"Text": text})


def _deliver_one(
    conn: psycopg.Connection, notification_id: int, settings: Settings, client: BaseClient | None
) -> None:
    claimed = _claim(conn, notification_id, settings, client)
    if claimed is None:
        return
    body, attempt = claimed
    error = ""
    try:
        _send(client, settings.ses_verified_to.strip(), body, notification_id)
        status = "SENT"
    except Exception as exc:
        retry = isinstance(exc, NOT_SENT_ERRORS) and attempt < MAX_ATTEMPTS
        status = "RETRY" if retry else "FAILED"
        error = f" ({type(exc).__name__})"
    with conn.transaction():
        conn.execute(SAVE, (status, notification_id))
    level = logging.INFO if status == "SENT" else logging.WARNING
    logger.log(level, "email of notification %s: %s%s", notification_id, status, error)


def deliver_pending(conn: psycopg.Connection, client: BaseClient | None, settings: Settings) -> None:
    """One pass. client is None in store mode. The connection must have no open transaction."""
    with conn.transaction():
        pending = [row[0] for row in conn.execute(PENDING).fetchall()]
    for notification_id in pending:
        try:
            _deliver_one(conn, notification_id, settings, client)
        except Exception as exc:  # one bad notification must not stop the others
            logger.error("email of notification %s: not handled (%s)", notification_id, type(exc).__name__)


def warn_about_unfinished(conn: psycopg.Connection) -> None:
    """For the start of the service: rows left in SENDING by a stop during a send."""
    with conn.transaction():
        count = conn.execute("SELECT count(*) FROM email_delivery WHERE status = 'SENDING'").fetchone()[0]
    if count:
        logger.warning("%s email(s) were left in SENDING and are not sent again", count)
