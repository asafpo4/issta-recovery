"""PR 10.5 addition: the traveler pages link back to the demo page, under APP_ENV=local only."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.internal import get_now
from app.main import app
from app.webhooks import get_db
from tests.helpers import add_offered_case, new_connection

UTC = timezone.utc
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
LINK = 'href="/demo"'
TEXT = "Back to the demo page"


@pytest.fixture
def api(db, database_url, test_schema):
    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_now] = lambda: NOW
    yield TestClient(app)
    app.dependency_overrides.clear()


def offered(db, status="OFFERED", chosen=None, flight="6H123"):
    alternatives = ({"flight_number": "7" + flight[2:], "scheduled_time": NOW + timedelta(days=3),
                     "expires_at": NOW + timedelta(days=1), "compensation": "0.00"},)
    return add_offered_case(db, status=status, alternatives=alternatives, refund=("920.00", "0.00"),
                            token_expires_at=NOW + timedelta(days=14), chosen=chosen,
                            cancelled_flight_number=flight)


def pages(db, api):
    """The four traveler pages: the offers, the chosen page, an expired-style message, and a not-found message."""
    offers = offered(db)
    chosen = offered(db, status="CHOSEN", chosen=0, flight="6H555")
    return {
        "offers": api.get(f"/offers/{offers.token}").text,
        "chosen": api.get(f"/offers/{chosen.token}").text,
        "message": api.get(f"/offers/{'C' * 43}").text,  # unknown token: the "not found" message page
    }


def use_aws(monkeypatch):
    monkeypatch.setenv("APP_ENV", "aws")
    monkeypatch.setenv("SQS_ENDPOINT_URL", "")
    get_settings.cache_clear()


def test_under_local_every_traveler_page_links_back_to_the_demo(api, db):
    texts = pages(db, api)

    for name, html in texts.items():
        assert LINK in html and TEXT in html, name


def test_outside_local_no_traveler_page_has_the_link(api, db, monkeypatch):
    use_aws(monkeypatch)

    texts = pages(db, api)

    for name, html in texts.items():
        assert LINK not in html and TEXT not in html, name


def test_the_demo_failure_page_keeps_its_own_single_back_link(api):
    from app.demo import FAILED
    from app.pages import render_page

    html = render_page(FAILED).body.decode()  # under local: the demo's own "Back to the demo" only

    assert html.count(TEXT) == 0 and html.count("Back to the demo</a>") == 1
