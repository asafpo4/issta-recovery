"""The law chunks must not hold a word the explanation guardrail rejects as a number word. The model copies words
from the passages, and a rejected copy sends the traveler the fixed template. The amounts come from code. No network."""
import json
from pathlib import Path

from app.explain_guardrail import NUMBER_WORD

PASSAGES_JSON = Path(__file__).resolve().parents[1] / "app" / "rules" / "law_passages.json"


def test_no_chunk_holds_a_number_word_in_its_header_or_its_text():
    chunks = json.loads(PASSAGES_JSON.read_text(encoding="utf-8"))
    assert len(chunks) == 7  # a changed count must be a deliberate edit, and an empty file must not pass
    found = {c.split("\n", 1)[0]: NUMBER_WORD.findall(c) for c in chunks if NUMBER_WORD.search(c)}
    assert found == {}
