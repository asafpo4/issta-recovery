"""The demo page on AWS (step 13.1): a password (DEMO_KEY), a form token, and no API docs.

The aws tests only set environment variables: no network, no AWS. suppliers-sim and the agent are fakes.
"""

import base64
import logging
import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings, load_settings
from app.demo import get_demo_client
from app.internal import get_now
from app.main import app
from app.webhooks import get_db
from tests.helpers import add_flight_with_booking, new_connection
from tests.test_demo import FORM, NOW, FakeSuppliers

KEY = "test-demo-key-0123456789"
DOC_PATHS = ["/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"]
POSTS = {"/demo/cancel": "flight_id={id}", "/demo/delay": "flight_id={id}&minutes=180", "/demo/timers": "shift=0"}


def basic(password: str, user: str = "demo") -> dict:
    return {"authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


def set_aws(monkeypatch, key: str = KEY):
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")
    monkeypatch.setenv("DEMO_KEY", key)
    get_settings.cache_clear()


@pytest.fixture
def suppliers():
    return FakeSuppliers()


@pytest.fixture
def api(db, database_url, test_schema, suppliers):
    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_now] = lambda: NOW
    app.dependency_overrides[get_demo_client] = lambda: suppliers.client
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def flight_id(db):
    add_flight_with_booking(db, scheduled_time=NOW + timedelta(days=3))
    db.commit()
    return db.execute("SELECT id FROM flight ORDER BY id LIMIT 1").fetchone()[0]


def form_token(api) -> str:
    page = api.get("/demo", headers=basic(KEY))
    return re.search(r'name="form_token" value="([0-9a-f]{64})"', page.text).group(1)


# ---------- the setting ----------


def test_empty_demo_key_means_none(monkeypatch):
    set_aws(monkeypatch, "")
    assert load_settings().demo_key is None


def test_short_demo_key_stops_the_service_without_printing_it(monkeypatch):
    set_aws(monkeypatch, "short-secret")
    with pytest.raises(SystemExit) as exc:
        load_settings()
    assert "DEMO_KEY" in str(exc.value)
    assert "short-secret" not in str(exc.value)


# ---------- reading the page ----------


@pytest.mark.parametrize("headers", [{}, basic(KEY)])
def test_aws_without_a_key_is_404(api, monkeypatch, headers):
    set_aws(monkeypatch, "")
    assert api.get("/demo", headers=headers).status_code == 404


@pytest.mark.parametrize(
    "headers",
    [
        {},
        basic("wrong-demo-key-0123456789"),
        basic(KEY[:-1]),
        basic(""),
        {"authorization": f"Bearer {KEY}"},
        {"authorization": "Basic not-base64!!"},
        {"authorization": "Basic " + base64.b64encode(b"\xff\xfe").decode()},
        {"authorization": "Basic " + base64.b64encode(KEY.encode()).decode()},  # no colon
    ],
)
def test_aws_with_a_wrong_password_asks_for_one(api, flight_id, monkeypatch, headers):
    set_aws(monkeypatch)
    response = api.get("/demo", headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Basic ")
    assert response.headers["cache-control"] == "no-store"
    assert 'class="flight"' not in response.text
    assert KEY not in response.text


def test_aws_with_the_password_shows_the_page(api, flight_id, monkeypatch):
    set_aws(monkeypatch)
    response = api.get("/demo", headers=basic(KEY, user="anything"))
    assert response.status_code == 200
    assert 'class="flight"' in response.text
    assert "local only" not in response.text
    assert "seats stay held until their real expiry time" in response.text
    assert response.text.count('name="form_token"') == 2  # the flight row and the timers
    assert KEY not in response.text


def test_local_page_needs_no_password_and_has_no_form_token(api, flight_id):
    response = api.get("/demo")
    assert response.status_code == 200
    assert "form_token" not in response.text
    assert "Issta Operations: Flight Disruptions (local only)" in response.text


# ---------- the buttons ----------


@pytest.mark.parametrize("path", POSTS)
def test_aws_post_without_the_password_does_nothing(api, flight_id, suppliers, monkeypatch, path):
    set_aws(monkeypatch)
    token = form_token(api)
    suppliers.requests.clear()
    body = POSTS[path].format(id=flight_id) + f"&form_token={token}"
    assert api.post(path, content=body, headers=FORM).status_code == 401
    assert suppliers.requests == []


@pytest.mark.parametrize("path", POSTS)
@pytest.mark.parametrize("extra", ["", "&form_token=", "&form_token=" + "0" * 64, "&form_token=%C3%A9", "twice"])
def test_aws_post_without_the_right_form_token_is_refused(api, flight_id, suppliers, monkeypatch, path, extra):
    set_aws(monkeypatch)
    if extra == "twice":
        extra = f"&form_token={form_token(api)}" * 2
    suppliers.requests.clear()
    body = POSTS[path].format(id=flight_id) + extra
    response = api.post(path, content=body, headers={**FORM, **basic(KEY)})
    assert response.status_code == 403
    assert suppliers.requests == []


@pytest.mark.parametrize("path", POSTS)
def test_aws_post_with_password_and_form_token_works(api, flight_id, suppliers, monkeypatch, path):
    set_aws(monkeypatch)
    body = POSTS[path].format(id=flight_id) + f"&form_token={form_token(api)}"
    suppliers.requests.clear()
    response = api.post(path, content=body, headers={**FORM, **basic(KEY)}, follow_redirects=False)
    assert response.status_code == 303
    assert suppliers.requests  # the cancellation, the time change, or the hold expiry


def test_neither_the_key_nor_the_form_token_is_logged(api, flight_id, monkeypatch, caplog):
    set_aws(monkeypatch)
    token = form_token(api)
    caplog.set_level(logging.DEBUG)
    api.get("/demo", headers=basic(KEY))
    api.get("/demo", headers=basic("wrong-demo-key-0123456789"))
    for body in (f"flight_id={flight_id}&form_token={token}", f"flight_id=0&form_token={token}"):
        api.post("/demo/cancel", content=body, headers={**FORM, **basic(KEY)}, follow_redirects=False)
    assert KEY not in caplog.text
    assert token not in caplog.text
    assert basic(KEY)["authorization"].split()[1] not in caplog.text


# ---------- the API docs ----------


@pytest.mark.parametrize("path", DOC_PATHS)
def test_api_docs_are_off_on_aws(monkeypatch, path):
    set_aws(monkeypatch)
    response = TestClient(app).get(path)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


@pytest.mark.parametrize("path", DOC_PATHS)
def test_api_docs_stay_on_locally(path):
    assert TestClient(app).get(path).status_code == 200
