import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from functools import partial

from botocore.client import BaseClient
from fastapi import FastAPI, Request

from app import email
from app.agent import get_agent_client
from app.config import Settings, get_settings
from app.db import connect, init_schema
from app.demo import router as demo_router
from app.errors import ERROR_CODES, error_response, install_error_handlers
from app.internal import router as internal_router
from app.pages import install_log_filter, router as pages_router
from app.suppliers import get_suppliers_client
from app.timers import TimerThread, retry_choices, run_timers
from app.webhooks import router as webhooks_router

log = logging.getLogger(__name__)

# FastAPI's own pages that describe the API. Port 8000 is the one open to the outside, so they exist locally only.
API_DOC_PATHS = {"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}


def run_timers_once() -> None:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    with connect() as conn:
        retry_choices(conn, get_agent_client(), settings.internal_key.get_secret_value(), now)
        run_timers(conn, get_suppliers_client(), now, settings.public_base_url)


def show_app_info_logs() -> None:
    """Print our own INFO lines to stderr, which systemd puts in the journal. Without this Python shows only
    warnings and errors. Only the "app" logger changes: the root and the libraries stay at WARNING."""
    logger = logging.getLogger("app")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        logger.addHandler(handler)


def run_email_once(client: BaseClient | None) -> None:
    try:
        with connect() as conn:
            email.deliver_pending(conn, client, get_settings())
    except Exception as exc:  # caught here, so the thread class does not report it as a timer failure
        log.error("email pass failed: %s", type(exc).__name__)


def start_email_thread(settings: Settings) -> TimerThread | None:
    if not settings.email_interval_seconds:
        return None
    # One client for the whole process. Store mode has none, so it cannot send.
    client = email.make_ses_client(settings) if settings.email_mode == "ses" else None
    # TimerThread only means "run this every N seconds". It is separate from the timers' thread, so
    # mail is not held back by their long interval.
    thread = TimerThread(partial(run_email_once, client), settings.email_interval_seconds)
    thread.name = "email"
    thread.start()
    return thread


@asynccontextmanager
async def lifespan(app: FastAPI):
    show_app_info_logs()
    # Check the settings when the service starts, so a bad .env stops it at once.
    get_settings()
    # Create the tables if they are missing (the seed command does the same).
    with connect() as conn:
        init_schema(conn)
        email.warn_about_unfinished(conn)  # once per start, even when the email thread is off
    interval = get_settings().timer_interval_seconds
    timers = TimerThread(run_timers_once, interval) if interval else None
    if timers:
        timers.start()
    emails = start_email_thread(get_settings())
    yield
    if emails:
        emails.stop()
    if timers:
        timers.stop()


app = FastAPI(title="trips-service", lifespan=lifespan)
install_error_handlers(app)
install_log_filter()  # the offer token never reaches uvicorn's access log
app.include_router(webhooks_router)
app.include_router(internal_router)
app.include_router(pages_router)
app.include_router(demo_router)


@app.middleware("http")
async def hide_api_docs(request: Request, call_next):
    # Checked on each request, not when the app is built: the settings are read only after the import.
    if request.url.path in API_DOC_PATHS and get_settings().app_env != "local":
        return error_response(request, 404, ERROR_CODES[404], "Not Found", {})
    return await call_next(request)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
