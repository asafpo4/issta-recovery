"""Shared error shape. Every error response has the same JSON form:

    {"error": {"code": ..., "message": ..., "details": ..., "request_id": ...}}

Covers HTTP errors (404, 405), validation errors (422) and unhandled
exceptions (500). This file is copied into each service (see plan.md).
"""

import uuid

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

# Stable, machine-readable code for each HTTP status we expect.
ERROR_CODES = {
    401: "unauthorized",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "validation_error",
    500: "internal_error",
    502: "bad_gateway",
}


def get_request_id(request: Request) -> str:
    """Use the caller's X-Request-ID if sent, otherwise a new uuid4.

    The value is stored on request.state, so the body and the header
    always carry the same id, even when this is called twice.
    """
    if not hasattr(request.state, "request_id"):
        request.state.request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    return request.state.request_id


def error_response(request: Request, status: int, code: str, message: str, details: dict) -> JSONResponse:
    request_id = get_request_id(request)
    body = {
        "error": {
            "code": code,
            "message": message,
            "details": details,
            "request_id": request_id,
        }
    }
    return JSONResponse(status_code=status, content=body, headers={"X-Request-ID": request_id})


async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = ERROR_CODES.get(exc.status_code, "http_error")
    return error_response(request, exc.status_code, code, str(exc.detail), {})


async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    details = {"errors": jsonable_encoder(exc.errors())}
    return error_response(request, 422, ERROR_CODES[422], "Request validation failed", details)


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    # The real exception is not sent to the client; it must be logged (logging comes in a later step).
    return error_response(request, 500, ERROR_CODES[500], "Internal server error", {})


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
