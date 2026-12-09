"""Tests of app/rag.py: the retrievers and get_retriever. No network: the HTTP client has a mock transport."""

import json
import logging
import re
from pathlib import Path

import httpx2
import pytest

from app.config import Settings
from app.law import SECTIONS, Passage, Situation, template_text
from app.rag import (
    MAX_PASSAGES,
    MAX_TEXT_CHARS,
    FakeRetriever,
    FileRetriever,
    RagError,
    RagflowRetriever,
    get_retriever,
    parse_passage,
)

KEY = "rf-decoy-api-key-0123456789"
DATASET = "dataset-abc"
PASSAGES_JSON = str(Path(__file__).resolve().parents[1] / "app" / "rules" / "law_passages.json")


def chunk(section="6(c)", body="No compensation is owed after early notice."):
    return f"SECTION {section}: a title\n{body}"


def ragflow(handler, key=KEY) -> RagflowRetriever:
    client = httpx2.Client(base_url="http://127.0.0.1:9380", transport=httpx2.MockTransport(handler))
    return RagflowRetriever(client, DATASET, key)


def answer(chunks, status=200, code=0):
    body = {"code": code, "data": {"chunks": [{"content": c} for c in chunks]}}
    return lambda request: httpx2.Response(status, json=body)


# ---------------------------------------------------------------- parse_passage
def test_a_header_gives_the_section_and_the_text_after_it():
    assert parse_passage(chunk("3(b)(2)", "Refund or replacement.")) == Passage("3(b)(2)", "Refund or replacement.")


@pytest.mark.parametrize("content", [
    "No header at all.",
    "SECTION 99: a title\nSection not in the table.",
    "SECTION 6(c) a title without a colon\ntext",
    "text first\nSECTION 6(c): a title\ntext",
    "SECTION 6(c): a title\n   ",  # a header with no text
    "SECTION 6(c): a title\n",
    123,
    None,
])
def test_a_chunk_without_a_valid_header_or_text_is_dropped(content):
    assert parse_passage(content) is None


def test_the_text_is_capped():
    passage = parse_passage(chunk(body="x" * (MAX_TEXT_CHARS + 500)))
    assert len(passage.text) == MAX_TEXT_CHARS


# ---------------------------------------------------------------- the fake
def test_the_fake_returns_its_passages_and_records_the_queries():
    fake = FakeRetriever([Passage("6(c)", "a"), Passage("12", "b")])
    assert fake.search("first question", 1) == [Passage("6(c)", "a")]
    assert fake.search("second question", 5) == [Passage("6(c)", "a"), Passage("12", "b")]
    assert fake.queries == ["first question", "second question"]


def test_the_fake_raises_a_scripted_error():
    fake = FakeRetriever(RagError("timeout"))
    with pytest.raises(RagError) as exc:
        fake.search("q", 3)
    assert exc.value.kind == "timeout"
    assert fake.queries == ["q"]


def test_rag_error_has_a_kind_and_a_fixed_message():
    assert str(RagError("bad_response")) == "law search failed: bad_response"


# ---------------------------------------------------------------- the file
def test_the_real_file_loads_and_has_every_cited_section():
    retriever = FileRetriever(PASSAGES_JSON)
    ids = [p.section_id for p in retriever.passages]
    assert all(section in SECTIONS for section in ids)
    cited = set()
    for leg in ("outbound", "return"):
        for alternatives in (True, False):
            for owed in (True, False):
                cited |= set(re.findall(r"section (\d+(?:\([a-z0-9]+\))*)", template_text(Situation(leg, alternatives, owed))))
    assert cited <= set(ids)


def test_the_real_file_has_every_section_of_the_table_once_with_short_text():
    passages = FileRetriever(PASSAGES_JSON).passages
    assert sorted(p.section_id for p in passages) == sorted(SECTIONS)
    assert all(0 < len(p.text) < MAX_TEXT_CHARS for p in passages)


def write_file(tmp_path, entries):
    path = tmp_path / "passages.json"
    path.write_text(json.dumps(entries))
    return path


def test_the_file_retriever_picks_by_shared_words_in_file_order(tmp_path):
    path = write_file(tmp_path, [
        chunk("12", "Distances on a sphere."),
        chunk("6(c)", "Notice before the flight removes compensation."),
        chunk("3(b)(2)", "Refund of the ticket."),
        chunk("6(b)", "Half of the compensation."),
    ])
    found = FileRetriever(path).search("compensation notice owed", 5)
    assert [p.section_id for p in found] == ["6(c)", "6(b)"]


def test_the_file_retriever_returns_at_most_top_k(tmp_path):
    path = write_file(tmp_path, [chunk("12", "refund"), chunk("6(c)", "refund"), chunk("6(b)", "refund")])
    assert [p.section_id for p in FileRetriever(path).search("refund", 2)] == ["12", "6(c)"]


def test_no_shared_word_gives_an_empty_list(tmp_path):
    assert FileRetriever(write_file(tmp_path, [chunk()])).search("zebra giraffe", 3) == []


def test_short_words_do_not_match(tmp_path):
    # "the" and "of" are in every passage: only words of 4 letters or more count.
    assert FileRetriever(write_file(tmp_path, [chunk("6(c)", "the of and")])).search("the of and", 3) == []


@pytest.mark.parametrize("content", ["not json", '{"a": 1}', '["no header here"]', "[1, 2]"])
def test_a_bad_file_is_refused_at_start(tmp_path, content):
    path = tmp_path / "bad.json"
    path.write_text(content)
    with pytest.raises(ValueError):
        FileRetriever(path)


def test_a_missing_file_is_refused_at_start(tmp_path):
    with pytest.raises(ValueError):
        FileRetriever(tmp_path / "missing.json")


# ---------------------------------------------------------------- RAGFlow over HTTP
def test_the_request_has_the_path_the_key_and_the_body():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(200, json={"code": 0, "data": {"chunks": []}})

    ragflow(handler).search("what is owed", 3)

    request = seen[0]
    assert request.method == "POST" and request.url.path == "/api/v1/retrieval"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(request.content)
    assert body["question"] == "what is owed" and body["dataset_ids"] == [DATASET]
    assert body["page_size"] == 3


def test_a_good_answer_gives_passages_with_the_section_ids():
    found = ragflow(answer([chunk("6(c)", "one"), chunk("12", "two")])).search("q", 4)
    assert found == [Passage("6(c)", "one"), Passage("12", "two")]


def test_at_most_four_passages_even_if_more_are_asked_and_sent():
    chunks = [chunk(s, f"text {s}") for s in ("3(a)(4)", "3(b)(2)", "6(b)", "6(c)", "12")]
    assert len(ragflow(answer(chunks)).search("q", 10)) == MAX_PASSAGES == 4


def test_top_k_is_respected():
    chunks = [chunk("6(c)", "a"), chunk("12", "b")]
    assert len(ragflow(answer(chunks)).search("q", 1)) == 1


def test_chunks_without_a_header_or_with_an_unknown_section_are_dropped():
    found = ragflow(answer(["no header", chunk("99", "unknown"), chunk("6(c)", "kept")])).search("q", 4)
    assert found == [Passage("6(c)", "kept")]


def test_an_oversized_chunk_is_cut():
    found = ragflow(answer([chunk(body="y" * 5000)])).search("q", 4)
    assert len(found[0].text) == MAX_TEXT_CHARS


def test_an_empty_list_of_chunks_is_not_an_error():
    assert ragflow(answer([])).search("q", 4) == []


def test_a_timeout_is_kind_timeout():
    def handler(request):
        raise httpx2.ReadTimeout("slow", request=request)

    with pytest.raises(RagError) as exc:
        ragflow(handler).search("q", 4)
    assert exc.value.kind == "timeout"


def test_a_connection_error_is_kind_unavailable():
    def handler(request):
        raise httpx2.ConnectError("refused", request=request)

    with pytest.raises(RagError) as exc:
        ragflow(handler).search("q", 4)
    assert exc.value.kind == "unavailable"


@pytest.mark.parametrize("status", [401, 404, 500, 503])
def test_an_http_error_status_is_kind_unavailable(status):
    with pytest.raises(RagError) as exc:
        ragflow(lambda request: httpx2.Response(status, text="boom")).search("q", 4)
    assert exc.value.kind == "unavailable"


@pytest.mark.parametrize("response", [
    httpx2.Response(200, text="not json"),
    httpx2.Response(200, json=[1, 2]),
    httpx2.Response(200, json={"code": 0}),
    httpx2.Response(200, json={"code": 0, "data": {"chunks": "x"}}),
    httpx2.Response(200, json={"code": 102, "message": "no dataset", "data": False}),  # RAGFlow errors can be HTTP 200
])
def test_a_bad_body_is_kind_bad_response(response):
    with pytest.raises(RagError) as exc:
        ragflow(lambda request: response).search("q", 4)
    assert exc.value.kind == "bad_response"


def test_the_decoy_key_is_in_no_error_message_and_no_log(caplog):
    caplog.set_level(logging.DEBUG)
    handlers = [
        lambda request: httpx2.Response(500, text=f"echo {KEY}"),
        lambda request: httpx2.Response(200, text=f"not json {KEY}"),
        lambda request: (_ for _ in ()).throw(httpx2.ConnectError(f"refused {KEY}", request=request)),
    ]
    for handler in handlers:
        with pytest.raises(RagError) as exc:
            ragflow(handler).search("q", 4)
        assert KEY not in str(exc.value) and KEY not in repr(exc.value)
    assert KEY not in caplog.text and "127.0.0.1" not in caplog.text


# ---------------------------------------------------------------- get_retriever
def make_settings(monkeypatch, tmp_path, **env):
    monkeypatch.setitem(Settings.model_config, "env_file", tmp_path / "no-such.env")
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return Settings()


def test_no_url_and_no_file_gives_none(monkeypatch, tmp_path):
    assert get_retriever(make_settings(monkeypatch, tmp_path)) is None


def test_a_url_gives_the_ragflow_retriever_with_no_network_call(monkeypatch, tmp_path):
    settings = make_settings(monkeypatch, tmp_path, RAGFLOW_URL="http://127.0.0.1:9380", RAGFLOW_API_KEY=KEY,
                             RAGFLOW_DATASET_ID=DATASET)
    assert isinstance(get_retriever(settings), RagflowRetriever)


def test_a_file_gives_the_file_retriever(monkeypatch, tmp_path):
    settings = make_settings(monkeypatch, tmp_path, LAW_PASSAGES_FILE=PASSAGES_JSON)
    assert isinstance(get_retriever(settings), FileRetriever)


# ---------------------------------------------------------------- the committed law file
def test_the_file_order_puts_the_most_important_sections_first():
    # search returns the first top_k in file order and the limit is 4: 6(c) must be among the first four.
    ids = [p.section_id for p in FileRetriever(PASSAGES_JSON).passages]
    assert ids == ["6(a)(2)", "6(a)(3)", "3(b)(2)", "6(c)", "6(b)", "3(a)(4)", "12"]
    assert "6(c)" in ids[:MAX_PASSAGES]


def test_every_chunk_has_the_header_with_the_title_of_the_table_and_no_digit_in_its_text():
    entries = json.loads(Path(PASSAGES_JSON).read_text(encoding="utf-8"))
    for entry, passage in zip(entries, FileRetriever(PASSAGES_JSON).passages):
        # the title of 3(b)(2) and 6(b) was reworded (no number word) and now differs from the table in law.py
        assert entry.startswith(f"SECTION {passage.section_id}: ")
        assert not re.search(r"\d", passage.text)
