"""Writes the law chunks as one text file each, for the RAGFlow upload (infra/README.md, block 22.1).

    python3 scripts/make_law_files.py OUTDIR

Each file holds exactly one chunk of app/rules/law_passages.json, in UTF-8, and is named after its section:
section-6-a-2.txt for "SECTION 6(a)(2)". Standard library only, so plain python3 works on the laptop.

WHY THE HEADER CHECK IS A COPY: the check of app/rag.py (parse_passage) imports the whole service, which needs
its packages. The tests (tests/test_make_law_files.py) run every file through parse_passage, so the two checks
cannot drift apart without a test failing.
"""

import json
import re
import sys
from pathlib import Path

PASSAGES_FILE = Path(__file__).resolve().parents[1] / "app" / "rules" / "law_passages.json"
# The same header shape as app/rag.py HEADER (see the note above).
HEADER = re.compile(r"SECTION ([0-9]{1,2}(?:\([a-z0-9]{1,2}\)){0,3}): [^\n]{1,120}\n")
USAGE = "make_law_files.py OUTDIR"


def file_part(section_id: str) -> str:
    """"6(a)(2)" -> "6-a-2": brackets become dashes, and no dash is left at either end."""
    return re.sub(r"[()]+", "-", section_id).strip("-")


def load_chunks(path: Path | None = None) -> list[tuple[str, str]]:
    """(section id, chunk) for every chunk. Raises ValueError when the file is not a JSON list of valid chunks."""
    # The default is read when the function runs, not when it is defined, so a test can point it elsewhere.
    path = PASSAGES_FILE if path is None else path
    try:
        chunks = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError("the law file cannot be read or is not JSON") from None
    if not isinstance(chunks, list):
        raise ValueError("the law file must hold a JSON list of chunks")
    found = []
    for chunk in chunks:
        header = HEADER.match(chunk) if isinstance(chunk, str) else None
        if header is None or not chunk[header.end():].strip():
            raise ValueError("every chunk needs a SECTION header and a text")
        found.append((header.group(1), chunk))
    return found


def write_files(outdir: Path) -> list[Path]:
    """Writes one file per chunk into outdir (made if missing). Returns the paths written.

    Every chunk is checked BEFORE the folder is made, so a bad law file leaves nothing behind."""
    chunks = load_chunks()
    outdir.mkdir(parents=True, exist_ok=True)
    written = []
    for section_id, chunk in chunks:
        path = outdir / f"section-{file_part(section_id)}.txt"
        # newline="" keeps the text exactly as it is in the file; encoding is UTF-8 on every system.
        with open(path, "w", encoding="utf-8", newline="") as file:
            file.write(chunk)
        written.append(path)
    return written


def main(argv: list[str] | None = None) -> int:
    """Writes the files and prints one line (0), or prints one line of error and returns 1."""
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(f"make_law_files: expected 1 argument: {USAGE}", file=sys.stderr)
        return 1
    outdir = Path(argv[0])
    try:
        written = write_files(outdir)
    except ValueError as exc:
        print(f"make_law_files: {exc}; no file was written", file=sys.stderr)
        return 1
    except OSError:
        print("make_law_files: the folder cannot be written", file=sys.stderr)
        return 1
    print(f"make_law_files: wrote {len(written)} files to {outdir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
