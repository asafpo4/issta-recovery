import logging
from datetime import datetime, timezone
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request

from app.config import get_settings
from app.consumer import Consumer
from app.errors import install_error_handlers
from app.execute import router as execute_router
from app.handler import make_handler
from app.llm import get_llm_client
from app.queue import get_sqs_client
from app.rules.amounts import load_amounts
from app.rules.distances import load_distances
from app.suppliers import get_suppliers_client
from app.trips import get_trips_client


@asynccontextmanager
async def lifespan(app: FastAPI):
    # The repo has no logging setup, so INFO lines would be lost under uvicorn. Set it once, here.
    # (Does nothing if logging is already configured, as under pytest.)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # Check the settings when the service starts, so a bad .env stops it at once.
    settings = get_settings()
    # The consumer thread starts even if the queue is down: it logs once and retries (see consumer.py).
    # The handler gets its clients and tables here. load_distances and load_amounts read the committed CSV
    # files: a bad file stops the service at start, like a bad .env.
    suppliers_client = get_suppliers_client(settings)
    app.state.suppliers_client = suppliers_client  # also used by POST /internal/execute
    handler = make_handler(
        settings,
        suppliers_client,
        get_trips_client(settings),
        load_distances(),
        load_amounts(),
        lambda: datetime.now(timezone.utc),
        get_llm_client(settings),  # built once; making the client calls nothing (the first call is the first job)
    )
    consumer = Consumer(get_sqs_client(settings), settings, handler)
    consumer.start()
    app.state.consumer = consumer
    yield
    consumer.stop()


app = FastAPI(title="agent-service", lifespan=lifespan)
install_error_handlers(app)
app.include_router(execute_router)


@app.get("/health")
def health(request: Request) -> dict[str, str]:
    # "status" is always "ok". "consumer" is the in-memory state of the thread: no network call.
    consumer = getattr(request.app.state, "consumer", None)
    return {"status": "ok", "consumer": consumer.state if consumer else "not_started"}
