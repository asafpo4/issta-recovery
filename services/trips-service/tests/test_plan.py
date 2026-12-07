"""PR 10.2: GET and PUT /internal/disruptions/{id}/plan."""

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.webhooks import get_db
from tests.helpers import add_case, new_connection

KEY = {"X-Internal-Key": "test-internal-key-0123456789"}


@pytest.fixture
def api(db, database_url, test_schema):
    def override():
        with new_connection(database_url, test_schema) as conn:
            yield conn

    app.dependency_overrides[get_db] = override
    yield TestClient(app)
    app.dependency_overrides.clear()


def disruption_of(db, case_id):
    row = db.execute("SELECT disruption_id FROM case_ WHERE id = %s", (case_id,)).fetchone()
    db.rollback()
    return row[0]


def test_no_plan_yet_and_the_open_cases(db, api):
    case_id = add_case(db)

    response = api.get(f"/internal/disruptions/{disruption_of(db, case_id)}/plan", headers=KEY)

    assert response.json() == {"plan": None, "open_case_ids": [case_id]}


@pytest.mark.parametrize("status", ["OFFERED", "CHOSEN", "DONE", "CONTACT", "INFORMED"])
def test_a_case_that_is_not_open_is_not_listed(db, api, status):
    case_id = add_case(db, status=status)

    response = api.get(f"/internal/disruptions/{disruption_of(db, case_id)}/plan", headers=KEY)

    assert response.json()["open_case_ids"] == []


def test_the_first_saved_plan_wins(db, api):
    url = f"/internal/disruptions/{disruption_of(db, add_case(db))}/plan"

    first = api.put(url, json={"plan": {"n": 1}}, headers=KEY)
    second = api.put(url, json={"plan": {"n": 2}}, headers=KEY)

    assert first.json() == second.json() == {"plan": {"n": 1}}
    assert api.get(url, headers=KEY).json()["plan"] == {"n": 1}


def test_an_unknown_disruption_is_404(db, api):
    assert api.get("/internal/disruptions/999/plan", headers=KEY).status_code == 404
    assert api.put("/internal/disruptions/999/plan", json={"plan": {}}, headers=KEY).status_code == 404


def test_the_plan_needs_the_internal_key(db, api):
    assert api.get("/internal/disruptions/1/plan").status_code == 401
    assert api.put("/internal/disruptions/1/plan", json={"plan": {}}).status_code == 401
