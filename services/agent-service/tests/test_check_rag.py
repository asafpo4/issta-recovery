"""scripts/check_rag.py (infra/README.md, block 24.1). No network and no real .env: the retriever is a fake, or
the real RagflowRetriever over a fake transport."""

import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx2
import pytest

from app.job_graph import search_query
from app.law import Passage
from app.rag import MAX_PASSAGES, FakeRetriever, RagError, RagflowRetriever
from scripts import check_rag

SERVICE = Path(__file__).resolve().parents[1]
URL = "http://10.20.30.40:9380"
KEY = "ragflow-secret-key-0123456789"
DATASET = "0123456789abcdef0123456789abcdef"
SECRETS = (KEY, DATASET, "10.20.30.40", "9380")
PASSAGES = [Passage("6(a)(2)", "text of the choice"), Passage("6(c)", "text of the exemption")]


def configured(monkeypatch, retriever):
    """main() with RAGFlow configured, and `retriever` in place of the one the settings would build."""
    monkeypatch.setattr(check_rag, "load_settings", lambda: SimpleNamespace(ragflow_url=URL))
    monkeypatch.setattr(check_rag, "get_retriever", lambda settings: retriever)


def ragflow(handler) -> RagflowRetriever:
    client = httpx2.Client(base_url=URL, transport=httpx2.MockTransport(handler))
    return RagflowRetriever(client, DATASET, KEY)


def output(capsys) -> str:
    captured = capsys.readouterr()
    return captured.out + captured.err


def no_secret(text: str):
    for value in SECRETS:
        assert value not in text


# ---------- check() ----------


def test_the_eight_situations_are_every_combination():
    situations = check_rag.all_situations()

    assert len(situations) == len(set(situations)) == 8
    assert {s.leg for s in situations} == {"outbound", "return"}
    assert {(s.has_alternatives, s.compensation_owed) for s in situations} == {
        (True, True), (True, False), (False, True), (False, False)
    }


def test_each_situation_is_searched_with_the_query_of_the_service():
    retriever = FakeRetriever(PASSAGES)

    found = check_rag.check(retriever)

    assert retriever.queries == [search_query(s) for s in check_rag.all_situations()]
    assert found == [(s, ["6(a)(2)", "6(c)"]) for s in check_rag.all_situations()]


def test_no_more_passages_are_asked_for_than_the_service_asks_for():
    asked = []

    class Recorder:
        def search(self, query, top_k):
            asked.append(top_k)
            return []

    check_rag.check(Recorder())

    assert asked == [MAX_PASSAGES] * 8


# ---------- main() ----------


def test_main_prints_eight_lines_of_section_ids_and_nothing_else(monkeypatch, capsys):
    configured(monkeypatch, FakeRetriever(PASSAGES))

    assert check_rag.main() == 0

    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert len(lines) == 8 and captured.err == ""
    assert lines[0] == "leg=outbound alternatives=yes compensation=yes: 6(a)(2), 6(c)"
    assert "text of the" not in captured.out  # ids only, never the passage text


def test_a_situation_with_no_section_exits_non_zero_and_shows_which(monkeypatch, capsys):
    configured(monkeypatch, FakeRetriever([]))

    assert check_rag.main() == 1

    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 8
    assert all(line.endswith(": (no section)") for line in lines)


@pytest.mark.parametrize(
    "error",
    [RagError("timeout"), RuntimeError(f"{URL} {KEY} {DATASET}"), ValueError(KEY)],
    ids=["rag error", "unexpected error", "value error"],
)
def test_an_error_is_one_line_with_the_class_name_only(monkeypatch, capsys, error):
    class Broken:
        def search(self, query, top_k):
            raise error

    configured(monkeypatch, Broken())

    assert check_rag.main() == 1

    text = output(capsys)
    assert text == f"check_rag: the search failed ({type(error).__name__})\n"
    no_secret(text)


def test_an_error_while_building_the_retriever_prints_no_value(monkeypatch, capsys):
    def broken(settings):
        raise httpx2.InvalidURL(f"bad url {URL} {KEY}")

    configured(monkeypatch, None)
    monkeypatch.setattr(check_rag, "get_retriever", broken)

    assert check_rag.main() == 1

    text = output(capsys)
    assert "InvalidURL" in text
    no_secret(text)


def raising(exc_type):
    def handler(request):
        raise exc_type(f"{request.url} {request.headers['authorization']}", request=request)

    return handler


@pytest.mark.parametrize(
    "handler",
    [
        raising(httpx2.ConnectError),
        raising(httpx2.ConnectTimeout),
        lambda request: httpx2.Response(401, text=f"bad key {KEY}"),
        lambda request: httpx2.Response(200, json={"code": 102, "message": f"no dataset {DATASET}"}),
        lambda request: httpx2.Response(200, text=f"<html>{URL}</html>"),
    ],
    ids=["refused", "timeout", "http 401", "ragflow error code", "not json"],
)
def test_the_real_retriever_leaks_nothing_when_the_server_misbehaves(monkeypatch, capsys, caplog, handler):
    configured(monkeypatch, ragflow(handler))

    assert check_rag.main() == 1

    text = output(capsys) + caplog.text
    assert "check_rag: the search failed (RagError)" in text
    no_secret(text)


def test_the_real_retriever_with_a_good_answer(monkeypatch, capsys):
    chunk = "SECTION 6(c): a title\nsome text"
    configured(monkeypatch, ragflow(lambda r: httpx2.Response(200, json={"code": 0, "data": {"chunks": [{"content": chunk}]}})))

    assert check_rag.main() == 0

    text = output(capsys)
    assert text.count(": 6(c)\n") == 8
    no_secret(text)


# ---------- the command of the runbook ----------


def test_the_runbook_command_without_ragflow_says_so_in_one_line(tmp_path):
    # A copy of the service with its own made-up .env, so the real one is never read.
    for folder in ("app", "scripts"):
        shutil.copytree(SERVICE / folder, tmp_path / folder, ignore=shutil.ignore_patterns("__pycache__"))
    (tmp_path / ".env").write_text(
        "APP_ENV=aws\nSUPPLIERS_URL=http://127.0.0.1:8001\nTRIPS_URL=http://127.0.0.1:8000\n"
        "INTERNAL_KEY=made-up-internal-key-0123\nSQS_ENDPOINT_URL=\nJOBS_QUEUE_NAME=q\nAWS_REGION=us-east-1\n"
        "RAGFLOW_URL=\nRAGFLOW_API_KEY=\nRAGFLOW_DATASET_ID=\n"
    )

    result = subprocess.run(
        [sys.executable, "-m", "scripts.check_rag"],
        cwd=tmp_path, env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=60,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == "check_rag: RAGFlow is not configured (RAGFLOW_URL is not set)\n"
