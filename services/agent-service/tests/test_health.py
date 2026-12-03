import boto3
from fastapi.testclient import TestClient
from moto import mock_aws

import app.main as main_module
from app.main import app


def test_health_returns_ok_and_consumer_not_started_before_lifespan():
    # No "with": the lifespan does not run, so the consumer was never started.
    client = TestClient(app)
    app.state.consumer = None

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "consumer": "not_started"}


def test_lifespan_starts_the_consumer_and_stops_it(monkeypatch):
    with mock_aws():
        sqs = boto3.client("sqs", region_name="us-east-1")
        monkeypatch.setattr(main_module, "get_sqs_client", lambda settings: sqs)

        with TestClient(app) as client:
            body = client.get("/health").json()
            consumer = app.state.consumer
            assert body["status"] == "ok"
            assert body["consumer"] in {"starting", "running"}

        # The with-block ended: the lifespan stopped the consumer.
        assert consumer.state == "stopped"
        assert not consumer.is_alive()


def test_health_stays_ok_when_the_queue_is_down(monkeypatch):
    class DownClient:
        def __getattr__(self, name):
            raise RuntimeError("queue is down")

    monkeypatch.setattr(main_module, "get_sqs_client", lambda settings: DownClient())

    with TestClient(app) as client:
        body = client.get("/health").json()

    assert body["status"] == "ok"


def test_the_lifespan_builds_the_real_handler_not_the_placeholder(monkeypatch):
    import app.consumer as consumer_module

    with mock_aws():
        sqs = boto3.client("sqs", region_name="us-east-1")
        monkeypatch.setattr(main_module, "get_sqs_client", lambda settings: sqs)

        with TestClient(app):
            handler = app.state.consumer.handler

    assert not hasattr(consumer_module, "handle_job")
    assert handler.__module__ == "app.handler"
