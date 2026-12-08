"""scripts/make_law_files.py writes the law chunks as text files for the RAGFlow upload (infra/README.md, block 22.1).

No network. The files must pass parse_passage (app/rag.py), the same check RAGFlow's answer goes through.
"""

import json

import pytest

from app.law import SECTIONS
from app.rag import parse_passage
from scripts import make_law_files

CHUNKS = json.loads(make_law_files.PASSAGES_FILE.read_text(encoding="utf-8"))


def test_one_file_for_each_chunk_of_the_law_file(tmp_path):
    written = make_law_files.write_files(tmp_path)

    assert len(written) == len(CHUNKS) == 7
    assert sorted(p.name for p in written) == sorted(p.name for p in tmp_path.iterdir())


def test_each_file_holds_exactly_its_chunk_in_utf8(tmp_path):
    written = make_law_files.write_files(tmp_path)

    texts = [p.read_text(encoding="utf-8") for p in written]
    assert sorted(texts) == sorted(CHUNKS)
    for path in written:
        assert path.read_bytes() == path.read_text(encoding="utf-8").encode("utf-8")


@pytest.mark.parametrize("chunk", CHUNKS)
def test_each_file_passes_parse_passage_with_its_own_section(tmp_path, chunk):
    written = make_law_files.write_files(tmp_path)
    path = next(p for p in written if p.read_text(encoding="utf-8") == chunk)

    passage = parse_passage(path.read_text(encoding="utf-8"))

    assert passage is not None
    assert path.name == f"section-{make_law_files.file_part(passage.section_id)}.txt"
    assert passage.section_id in SECTIONS


def test_file_names_are_plain_ascii_and_unique(tmp_path):
    names = [p.name for p in make_law_files.write_files(tmp_path)]

    assert len(set(names)) == len(names)
    assert all(name.isascii() and "(" not in name and ")" not in name for name in names)
    assert "section-6-a-2.txt" in names and "section-12.txt" in names


@pytest.mark.parametrize(
    "section, part",
    [("6(a)(2)", "6-a-2"), ("3(b)(2)", "3-b-2"), ("6(b)", "6-b"), ("12", "12")],
)
def test_the_file_part_of_a_section(section, part):
    assert make_law_files.file_part(section) == part


def test_a_broken_chunk_stops_the_script_and_writes_nothing(tmp_path, monkeypatch, capsys):
    broken = tmp_path / "law.json"
    broken.write_text(json.dumps(["no header here"]), encoding="utf-8")
    monkeypatch.setattr(make_law_files, "PASSAGES_FILE", broken)
    outdir = tmp_path / "out"

    assert make_law_files.main([str(outdir)]) == 1

    assert not outdir.exists()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("make_law_files: ") and captured.err.count("\n") == 1


def test_main_writes_seven_files_and_prints_one_line(tmp_path, capsys):
    outdir = tmp_path / "asaf-issta-law"

    assert make_law_files.main([str(outdir)]) == 0

    assert len(list(outdir.iterdir())) == 7
    out = capsys.readouterr().out
    assert out.count("\n") == 1 and "7 files" in out


@pytest.mark.parametrize("argv", [[], ["one", "two"]])
def test_a_wrong_number_of_arguments_gives_one_line(tmp_path, monkeypatch, capsys, argv):
    monkeypatch.chdir(tmp_path)

    assert make_law_files.main(argv) == 1

    captured = capsys.readouterr()
    assert captured.err.count("\n") == 1 and "make_law_files:" in captured.err
    assert list(tmp_path.iterdir()) == []
