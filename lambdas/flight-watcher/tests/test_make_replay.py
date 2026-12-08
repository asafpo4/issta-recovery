"""make_replay.py writes the one-row saved feed answer of the demo (infra/README.md, block 21). No network."""

import pytest

import handler
import make_replay


def run(tmp_path, number="890", direction="D", when="2026-12-15 10:00"):
    target = tmp_path / "replay.json"
    return make_replay.main([number, direction, when, str(target)]), target


def test_the_file_is_a_saved_feed_answer_with_one_cancelled_row(tmp_path, capsys):
    code, target = run(tmp_path)

    assert code == 0
    assert handler.load_saved(str(target)) == [
        {
            "CHFLTN": "6H 890",
            "CHAORD": "D",
            "CHSTOL": "2026-12-15T10:00:00",
            "CHPTOL": "2026-12-15T10:00:00",
            "CHRMINE": "CANCELED",
        }
    ]
    out = capsys.readouterr().out
    assert out.count("\n") == 1 and str(target) in out


def test_the_watcher_posts_the_row_unchanged(tmp_path):
    _, target = run(tmp_path)
    records = handler.load_saved(str(target))

    assert handler.to_rows(records) == records


@pytest.mark.parametrize("number", ["890", "6H890", "6H 890", "6h890"])
def test_the_number_may_carry_the_airline_code(tmp_path, number):
    _, target = run(tmp_path, number=number)

    assert handler.load_saved(str(target))[0]["CHFLTN"] == "6H 890"


@pytest.mark.parametrize(
    "bad",
    [
        {"number": "NUMBER"},
        {"number": "12345"},
        {"number": ""},
        {"direction": "X"},
        {"direction": "d "},
        {"when": "YYYY-MM-DD HH:MM"},
        {"when": "2026-12-15"},
        {"when": "2026-12-15T10:00"},
        {"when": "15-12-2026 10:00"},
        {"when": "2026-02-30 10:00"},
    ],
)
def test_a_wrong_argument_gives_one_line_and_no_file(tmp_path, capsys, bad):
    code, target = run(tmp_path, **bad)

    assert code == 1
    assert not target.exists()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("make_replay: ") and captured.err.count("\n") == 1


@pytest.mark.parametrize("argv", [[], ["890", "D", "2026-12-15 10:00"], ["890", "D", "2026-12-15", "10:00", "f"]])
def test_a_wrong_number_of_arguments_gives_one_line(tmp_path, monkeypatch, capsys, argv):
    monkeypatch.chdir(tmp_path)  # so a file written by mistake would show up here

    assert make_replay.main(argv) == 1

    assert capsys.readouterr().err.count("\n") == 1
    assert list(tmp_path.iterdir()) == []


def test_a_file_that_cannot_be_written_gives_one_line(tmp_path, capsys):
    code = make_replay.main(["890", "D", "2026-12-15 10:00", str(tmp_path / "missing" / "replay.json")])

    assert code == 1
    assert capsys.readouterr().err.count("\n") == 1
