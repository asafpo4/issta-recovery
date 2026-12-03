from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import get_settings
from app.db import connect, init_schema
from app.demo import router as demo_router
from app.errors import install_error_handlers
from app.internal import router as internal_router
from app.pages import install_log_filter, router as pages_router
from app.webhooks import router as webhooks_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Check the settings when the service starts, so a bad .env stops it at once.
    get_settings()
    # Create the tables if they are missing (the seed command does the same).
    with connect() as conn:
        init_schema(conn)
    yield


app = FastAPI(title="trips-service", lifespan=lifespan)
install_error_handlers(app)
install_log_filter()  # the offer token never reaches uvicorn's access log
app.include_router(webhooks_router)
app.include_router(internal_router)
app.include_router(pages_router)
app.include_router(demo_router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
