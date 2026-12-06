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


def test_the_lifespan_builds_the_retriever_once_and_gives_it_to_the_handler(monkeypatch):
    from app.law import Passage
    from app.rag import FakeRetriever

    retriever = FakeRetriever([Passage("6(c)", "x")])
    built, given = [], []
    real_make_handler = main_module.make_handler
    monkeypatch.setattr(main_module, "get_retriever", lambda settings: built.append(settings) or retriever)
    monkeypatch.setattr(main_module, "make_handler", lambda *a, **k: given.append(k.get("retriever")) or real_make_handler(*a, **k))

    with mock_aws():
        monkeypatch.setattr(main_module, "get_sqs_client", lambda settings: boto3.client("sqs", region_name="us-east-1"))
        with TestClient(app):
            pass

    assert len(built) == 1 and given == [retriever]


def test_a_bad_law_file_stops_the_service_at_start(monkeypatch, tmp_path):
    import pytest

    bad = tmp_path / "bad.json"
    bad.write_text("not json")
    monkeypatch.setenv("LAW_PASSAGES_FILE", str(bad))
    monkeypatch.setattr(main_module, "get_sqs_client", lambda settings: None)

    with pytest.raises(ValueError):
        with TestClient(app):
            pass
