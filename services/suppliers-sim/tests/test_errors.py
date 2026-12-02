from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.errors import install_error_handlers
from app.main import app

ERROR_KEYS = {"code", "message", "details", "request_id"}


def test_unknown_route_returns_error_shape():
    client = TestClient(app)

    response = client.get("/no-such-route")

    assert response.status_code == 404
    error = response.json()["error"]
    assert set(error) == ERROR_KEYS
    assert error["code"] == "not_found"
    assert error["request_id"]


def test_validation_error_returns_error_shape_and_keeps_request_id():
    # A small app with one typed route, so a bad value gives a 422.
    small_app = FastAPI()
    install_error_handlers(small_app)

    @small_app.get("/items/{item_id}")
    def read_item(item_id: int) -> dict[str, int]:
        return {"item_id": item_id}

    client = TestClient(small_app)

    response = client.get("/items/not-a-number", headers={"X-Request-ID": "req-123"})

    assert response.status_code == 422
    error = response.json()["error"]
    assert set(error) == ERROR_KEYS
    assert error["code"] == "validation_error"
    assert error["details"]["errors"]
    assert error["request_id"] == "req-123"
    assert response.headers["X-Request-ID"] == "req-123"


def test_wrong_method_returns_error_shape():
    client = TestClient(app)

    response = client.post("/health")

    assert response.status_code == 405
    error = response.json()["error"]
    assert set(error) == ERROR_KEYS
    assert error["code"] == "method_not_allowed"
    assert error["request_id"]


def test_conflict_returns_error_shape():
    # A route that answers 409, like a hold on a seat that is no longer free.
    conflict_app = FastAPI()
    install_error_handlers(conflict_app)

    @conflict_app.get("/conflict")
    def conflict() -> None:
        raise HTTPException(status_code=409, detail="Not enough free seats")

    client = TestClient(conflict_app)

    response = client.get("/conflict")

    assert response.status_code == 409
    error = response.json()["error"]
    assert set(error) == ERROR_KEYS
    assert error["code"] == "conflict"
    assert error["message"] == "Not enough free seats"
    assert error["request_id"]


def test_bad_gateway_returns_error_shape():
    # A route that answers 502, like a call to trips-service that failed.
    gateway_app = FastAPI()
    install_error_handlers(gateway_app)

    @gateway_app.get("/gateway")
    def gateway() -> None:
        raise HTTPException(status_code=502, detail="trips-service could not be reached")

    client = TestClient(gateway_app)

    response = client.get("/gateway")

    assert response.status_code == 502
    error = response.json()["error"]
    assert set(error) == ERROR_KEYS
    assert error["code"] == "bad_gateway"
    assert error["message"] == "trips-service could not be reached"
    assert error["request_id"]


def test_unhandled_exception_returns_generic_error_shape():
    # A route that always raises. The real message must not reach the client.
    crash_app = FastAPI()
    install_error_handlers(crash_app)

    @crash_app.get("/crash")
    def crash() -> None:
        raise RuntimeError("secret database detail")

    client = TestClient(crash_app, raise_server_exceptions=False)

    response = client.get("/crash")

    assert response.status_code == 500
    error = response.json()["error"]
    assert set(error) == ERROR_KEYS
    assert error["code"] == "internal_error"
    assert error["message"] == "Internal server error"
    assert error["details"] == {}
    assert error["request_id"]
    assert "secret database detail" not in response.text


def test_unauthorized_returns_error_shape():
    # A route that answers 401, like a webhook with a missing or wrong key.
    auth_app = FastAPI()
    install_error_handlers(auth_app)

    @auth_app.get("/auth")
    def auth() -> None:
        raise HTTPException(status_code=401, detail="Missing or wrong webhook key")

    client = TestClient(auth_app)

    response = client.get("/auth")

    assert response.status_code == 401
    error = response.json()["error"]
    assert set(error) == ERROR_KEYS
    assert error["code"] == "unauthorized"
    assert error["message"] == "Missing or wrong webhook key"
    assert error["request_id"]
