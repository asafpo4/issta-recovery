"""The --langfuse flag of `python -m app.evals` (18.4): off by default, one clear line without keys, no keys printed."""

import uuid

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.config import get_settings
from app.evals import runner
from app.evals.runner import main
from tests.test_evals_langfuse_scores import RecordingLangfuse, roots
from tests.tracing_helpers import SECRET_KEY

FAKE_PUBLIC = "pk-lf-flag-test-public"
FAKE_SECRET = "sk-lf-flag-test-secret-never-printed-0123456789"


@pytest.fixture(autouse=True)
def no_langfuse_settings(monkeypatch):
    # An environment variable wins over .env, and an empty one means "not set": a real .env of the developer can
    # never reach these tests.
    for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"):
        monkeypatch.setenv(name, "")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def with_langfuse_settings(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", FAKE_PUBLIC)
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", FAKE_SECRET)
    monkeypatch.setenv("LANGFUSE_HOST", "https://us.cloud.langfuse.com")


@pytest.fixture
def made(monkeypatch):
    """Replaces make_client by one that gives a recording client and remembers what it was asked for."""
    exporter = InMemorySpanExporter()
    client = RecordingLangfuse(
        public_key=f"pk-lf-test-{uuid.uuid4().hex}", secret_key=SECRET_KEY, base_url="http://127.0.0.1:9",
        environment="eval-offline", tracer_provider=TracerProvider(), span_exporter=exporter,
    )
    client.recorded, client.exporter = [], exporter
    asked = []

    def fake_make_client(settings, mode):
        asked.append(mode)
        return client

    monkeypatch.setattr(runner, "make_client", fake_make_client)
    yield client, asked
    client.shutdown()


def test_without_the_flag_no_client_is_made_and_nothing_is_sent(monkeypatch, capsys):
    def boom(settings, mode):
        raise AssertionError("a Langfuse client was made without the flag")

    monkeypatch.setattr(runner, "make_client", boom)
    assert main([]) == 0
    assert "langfuse:" not in capsys.readouterr().out.lower()


def test_the_flag_without_langfuse_settings_fails_with_one_clear_line_that_names_no_key(monkeypatch, capsys):
    def boom(settings, mode):
        raise AssertionError("a client was made without settings")

    monkeypatch.setattr(runner, "make_client", boom)
    assert main(["--langfuse"]) == 2
    captured = capsys.readouterr()
    lines = [line for line in captured.err.splitlines() if line.strip()]
    assert len(lines) == 1 and "Langfuse" in lines[0] and "nothing was sent" in lines[0].lower()
    for word in ("key", "secret", "LANGFUSE_", "token", "password"):
        assert word.lower() not in lines[0].lower()
    assert captured.out == ""  # nothing ran either: the table is not printed


def test_the_flag_runs_the_scenarios_sends_them_and_prints_one_summary_line(with_langfuse_settings, made, capsys):
    client, asked = made
    assert main(["--langfuse"]) == 0
    out = capsys.readouterr().out
    assert asked == ["offline"]
    # 22 scenarios = 22 traces. 12 Q1 x 9 scores + 10 Q2 x 4 scores = 108 + 40 = 148 (a Q1 sends up to 9, a Q2 sends 4;
    # none of the 9 is None in these scenarios).
    assert len(roots(client)) == 22 and len(client.recorded) == 148
    summary = [line for line in out.splitlines() if line.startswith("langfuse:")]
    assert summary == ["langfuse: sent 22 traces and 148 scores, environment eval-offline, mode offline."]
    assert out.splitlines()[0].startswith("Scenario")  # the table is printed as before


def test_no_key_and_no_host_is_ever_printed(with_langfuse_settings, made, capsys):
    main(["--langfuse"])
    captured = capsys.readouterr()
    for text in (FAKE_PUBLIC, FAKE_SECRET, "langfuse.com", "http"):
        assert text not in captured.out and text not in captured.err


def test_a_failed_scenario_still_exits_1_with_the_flag(with_langfuse_settings, made, monkeypatch, capsys):
    import dataclasses

    from app.evals.scenarios import scenario_by_name

    e1 = scenario_by_name("E1")
    bad = dataclasses.replace(e1, model_texts=(
        "You may choose a refund or a replacement flight, as you prefer {6(a)(2)}. "
        "Compensation can be removed when you were told long enough before the flight {6(c)}.",
    ))
    monkeypatch.setattr(runner, "SCENARIOS", (bad,))
    assert main(["--langfuse"]) == 1
    client, _ = made
    assert any(c["name"] == "final_correct" and c["value"] == 0.0 for c in client.recorded)  # the miss is sent too


def test_a_client_that_cannot_be_built_gives_one_line_and_exit_2(with_langfuse_settings, monkeypatch, capsys):
    def broken(settings, mode):
        raise RuntimeError("SECRET-DETAIL with a url http://x and sk-lf-123")

    monkeypatch.setattr(runner, "make_client", broken)
    assert main(["--langfuse"]) == 2
    captured = capsys.readouterr()
    lines = [line for line in captured.err.splitlines() if line.strip()]
    assert len(lines) == 1 and "RuntimeError" in lines[0]  # the class name only
    assert "SECRET-DETAIL" not in captured.err and "sk-lf" not in captured.err and captured.out == ""


def test_a_send_that_fails_exits_3_with_the_class_name_only(with_langfuse_settings, made, monkeypatch, capsys):
    client, _ = made

    def broken(**kwargs):
        raise OSError("SECRET-DETAIL http://x")

    monkeypatch.setattr(client, "start_as_current_observation", broken)
    assert main(["--langfuse"]) == 3
    out = capsys.readouterr().out
    assert "langfuse: could not send 22 of 22 traces (OSError)" in out and "SECRET-DETAIL" not in out


def test_an_unknown_option_is_still_refused_and_the_usage_names_the_flag(capsys):
    assert main(["--langfuse", "--real-model"]) == 2
    assert "--langfuse" in capsys.readouterr().err
