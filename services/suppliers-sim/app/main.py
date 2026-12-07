from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.airline import router as airline_router
from app.config import get_settings
from app.db import connect, init_schema
from app.errors import install_error_handlers
from app.holds import router as holds_router
from app.hotels import router as hotels_router
from app.seats import router as seats_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Check the settings when the service starts, so a bad .env stops it at once.
    get_settings()
    # Create the tables if they are missing.
    with connect() as conn:
        init_schema(conn)
    yield


app = FastAPI(title="suppliers-sim", lifespan=lifespan)
install_error_handlers(app)
app.include_router(seats_router)
app.include_router(holds_router)
app.include_router(hotels_router)
app.include_router(airline_router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
