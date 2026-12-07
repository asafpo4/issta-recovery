"""Law passages for the explanation (PR 7.3): where they come from. Nothing calls this yet (7.7 does).

One method, three sources behind it:
  FakeRetriever      scripted passages or an error, for tests
  FileRetriever      a local JSON file (app/rules/law_passages.json), for a run on the laptop
  RagflowRetriever   the RAGFlow server over HTTP (the real server comes in M3)

A passage is one chunk of text that starts with a header line:  SECTION 6(c): a title
The same format is used in the file and in the RAGFlow dataset, and ONE function (parse_passage) reads it.
A chunk with no valid header, or with a section that is not in SECTIONS, is dropped: the code cites only
sections it knows.

Failures: RagError with one of three kinds. The message has the kind only: never the URL, the key, or the body.
A RagError never leaves agent-service (no HTTP answer carries it); the caller falls back to the template.
"""

import json
import logging
import re
from pathlib import Path
from typing import Literal, Protocol

import httpx2

from app.config import Settings
from app.law import SECTIONS, Passage

logger = logging.getLogger(__name__)
# The HTTP library logs every request at INFO, WITH the full URL. No URL may reach a log.
for _noisy in ("httpx2", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

MAX_PASSAGES = 4  # one explanation needs a few sections, not a page of law
MAX_TEXT_CHARS = 1200  # a longer chunk is cut: the prompt stays small
SIMILARITY_THRESHOLD = 0.2
CONNECT_TIMEOUT_S = 2
HEADER = re.compile(r"SECTION ([0-9]{1,2}(?:\([a-z0-9]{1,2}\)){0,3}): [^\n]{1,120}\n")
WORD = re.compile(r"[a-z]{4,}")  # only words of 4 letters or more count: "the" and "of" are in every passage

ErrorKind = Literal["timeout", "unavailable", "bad_response"]


class RagError(Exception):
    """The law search failed. kind says why. The message never holds more than the kind."""

    def __init__(self, kind: ErrorKind):
        self.kind = kind
        super().__init__(f"law search failed: {kind}")


class LawRetriever(Protocol):
    def search(self, query: str, top_k: int) -> list[Passage]: ...


def parse_passage(content: object) -> Passage | None:
    """The passage in one chunk, or None when the chunk is not usable: not text, no header at its start, a
    section that is not in SECTIONS, or no text after the header. The text is cut at MAX_TEXT_CHARS."""
    if not isinstance(content, str):
        return None
    header = HEADER.match(content)
    if header is None or header.group(1) not in SECTIONS:
        return None
    text = content[header.end():].strip()[:MAX_TEXT_CHARS].strip()
    return Passage(header.group(1), text) if text else None


class FakeRetriever:
    """A scripted source. Gives the same passages on every call (at most top_k), or raises the given error."""

    def __init__(self, result: list[Passage] | RagError):
        self._result = result
        self.queries: list[str] = []  # what it was asked, for tests

    def search(self, query: str, top_k: int) -> list[Passage]:
        self.queries.append(query)
        if isinstance(self._result, RagError):
            raise self._result
        return self._result[:top_k]


class FileRetriever:
    """Reads a JSON list of chunks once, at start. A bad file is a ValueError then, not in the middle of a job."""

    def __init__(self, path: str | Path):
        try:
            entries = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ValueError("the law passages file cannot be read or is not JSON") from None
        if not isinstance(entries, list):
            raise ValueError("the law passages file must hold a JSON list of chunks")
        passages = [parse_passage(entry) for entry in entries]
        if None in passages:
            raise ValueError("every chunk of the law passages file needs a valid SECTION header and a text")
        self.passages: list[Passage] = passages

    def search(self, query: str, top_k: int) -> list[Passage]:
        """The passages that share at least one word with the query, in file order, at most top_k."""
        wanted = set(WORD.findall(query.lower()))
        found = [p for p in self.passages if wanted & set(WORD.findall(f"{SECTIONS[p.section_id]} {p.text}".lower()))]
        return found[:top_k]


class RagflowRetriever:
    """POST {base_url}/api/v1/retrieval with a Bearer key. The client holds the base URL and the timeouts.
    The request and answer shape is from RAGFlow's HTTP API as we know it: it is checked on the real server in M3."""

    def __init__(self, client: httpx2.Client, dataset_id: str, api_key: str):
        self._client = client
        self._dataset_id = dataset_id
        self._api_key = api_key  # only used in the header; never in a message or a log

    def search(self, query: str, top_k: int) -> list[Passage]:
        limit = min(top_k, MAX_PASSAGES)
        body = {
            "question": query,
            "dataset_ids": [self._dataset_id],
            "page_size": limit,
            "similarity_threshold": SIMILARITY_THRESHOLD,
        }
        try:
            response = self._client.post(
                "/api/v1/retrieval", json=body, headers={"Authorization": f"Bearer {self._api_key}"}
            )
        except httpx2.TimeoutException:
            raise self._failed("timeout") from None
        except httpx2.HTTPError:
            raise self._failed("unavailable") from None
        if response.status_code != 200:
            raise self._failed("unavailable")
        passages = (parse_passage(content) for content in self._contents(response))
        return [p for p in passages if p is not None][:limit]

    def _contents(self, response: httpx2.Response) -> list[object]:
        # RAGFlow answers {"code": 0, "data": {"chunks": [{"content": ...}]}}. A "code" other than 0 is an error
        # even with HTTP 200. Anything else is bad_response.
        try:
            data = response.json()
            if data["code"] != 0:
                raise ValueError
            chunks = data["data"]["chunks"]
            if not isinstance(chunks, list):
                raise ValueError
            return [chunk.get("content") for chunk in chunks]
        except (ValueError, KeyError, TypeError, AttributeError):
            raise self._failed("bad_response") from None

    @staticmethod
    def _failed(kind: ErrorKind) -> RagError:
        logger.warning("law search failed: %s", kind)  # the kind only
        return RagError(kind)


def get_retriever(settings: Settings) -> LawRetriever | None:
    """The source chosen by the settings, or None: no RAGFlow and no file means every case gets the template.
    Building it makes no network call. The settings validators guarantee that a URL and a file are not both set."""
    if settings.ragflow_url is not None:
        client = httpx2.Client(
            base_url=settings.ragflow_url,
            timeout=httpx2.Timeout(
                connect=CONNECT_TIMEOUT_S, read=settings.ragflow_timeout_seconds,
                write=settings.ragflow_timeout_seconds, pool=CONNECT_TIMEOUT_S,
            ),
            follow_redirects=False,
        )
        return RagflowRetriever(client, settings.ragflow_dataset_id, settings.ragflow_api_key.get_secret_value())
    if settings.law_passages_file is not None:
        return FileRetriever(settings.law_passages_file)
    return None
