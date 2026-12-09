"""18.8d: --show-text of the real run, and the offline scenario E11. A fake model only: no network, no AWS."""

import json

import pytest

from app.evals import runner
from app.evals.real_run import main_real, parse_args
from app.evals.scenarios import SCENARIOS, scenario_by_name
from app.llm import FakeLlm
from tests.test_evals_langfuse_scores import RecordingLangfuse  # noqa: F401  (the fixtures below use it)
from tests.test_evals_real import (SENTINEL, ask_yes, explanation_text, fake_settings, go, made,  # noqa: F401
                                   terminal, the_real_client_can_never_be_built, with_langfuse_settings)
from tests.test_evals_real import Factory, Garbage  # noqa: F401
from app.evals.runner import LAW_FILE, _with_markers
from app.job_graph import MAX_PASSAGES, search_query
from app.law import Situation
from app.rag import FileRetriever


def wrong_text() -> str:
    """Cites every required section of E1 (so the guardrail accepts it) but says a forbidden thing."""
    scenario = scenario_by_name("E1")
    passages = FileRetriever(LAW_FILE).search(search_query(Situation(*scenario.situation)), MAX_PASSAGES)
    return _with_markers(
        f"You may choose a refund or a replacement flight {{6(a)(2)}}. "
        f"{SENTINEL} you are not entitled to compensation {{6(a)(3)}}.", passages)


# ------------------------------------------------------------------------------------------------ the flag
def test_the_flag_is_off_by_default_and_is_parsed_when_given():
    assert parse_args(["--real"]).show_text is False
    assert parse_args(["--real", "--show-text"]).show_text is True
    assert parse_args(["--show-text", "--runs", "2", "--real"]).show_text is True


def test_the_flag_given_twice_or_without_real_is_a_usage_error():
    from app.evals.real_run import UsageError

    with pytest.raises(UsageError):
        parse_args(["--real", "--show-text", "--show-text"])
    with pytest.raises(UsageError):
        parse_args(["--show-text"])


def test_the_help_says_where_the_text_goes_and_that_the_scenarios_are_synthetic():
    usage = runner.USAGE
    assert "--show-text" in usage and "terminal" in usage and "synthetic" in usage and "personal data" in usage


# ------------------------------------------------------------------------------------------------ the output
def test_without_the_flag_a_wrong_text_is_never_printed(capsys):
    code, _ = go(["--real", "--runs", "1"], FakeLlm(wrong_text()), names=("E1",))
    captured = capsys.readouterr()
    assert code == 1  # final_correct=0 is still reported as a hard failure
    assert "FAIL: E1 run 1: final_correct=0" in captured.out
    assert SENTINEL not in captured.out + captured.err


def test_with_the_flag_the_wrong_text_is_printed_under_its_scenario_and_run(capsys):
    code, _ = go(["--real", "--runs", "2", "--show-text"],
                 FakeLlm([explanation_text("E1"), wrong_text()]), names=("E1",))
    out = capsys.readouterr().out
    assert code == 1
    lines = out.splitlines()
    at = next(i for i, line in enumerate(lines) if line.startswith("TEXT: E1 run 2"))
    assert SENTINEL in lines[at + 1]
    assert "E1 run 1" not in "".join(line for line in lines if line.startswith("TEXT:"))  # the right run: no text
    assert out.count(SENTINEL) == 1


def test_with_the_flag_a_run_that_is_correct_prints_no_text(capsys):
    go(["--real", "--runs", "1", "--show-text"], FakeLlm(explanation_text("E1")), names=("E1",))
    assert "TEXT:" not in capsys.readouterr().out


def test_with_the_flag_a_q1_scenario_prints_no_text(capsys):
    go(["--real", "--runs", "1", "--show-text"], FakeLlm(SENTINEL + " not json"), names=("A1",))
    assert SENTINEL not in capsys.readouterr().out


def test_with_the_flag_nothing_goes_to_langfuse_a_file_or_the_log(made, with_langfuse_settings, capsys, caplog,
                                                                   tmp_path, monkeypatch):
    client, _ = made
    monkeypatch.chdir(tmp_path)
    go(["--real", "--langfuse", "--runs", "1", "--show-text"], FakeLlm(wrong_text()), names=("E1",))
    client.flush()
    everything = json.dumps([[{k: str(v) for k, v in s.attributes.items()} for s in
                              client.exporter.get_finished_spans()], client.recorded], default=str)
    assert SENTINEL not in everything  # the Langfuse fake got scores and names only
    assert SENTINEL in capsys.readouterr().out  # while the terminal did get the text
    assert SENTINEL not in caplog.text
    assert list(tmp_path.iterdir()) == []  # no file was written


def test_the_code_prints_the_text_with_print_only():
    from pathlib import Path

    from app.evals import real_run

    source = Path(real_run.__file__).read_text()
    assert "show_text" in source
    assert "logger" not in source and "logging" not in source and "open(" not in source


# ------------------------------------------------------------------------------------------------ E11
def test_there_are_23_scenarios_and_e11_is_the_last():
    assert len(SCENARIOS) == 23 and SCENARIOS[-1].name == "E11"


def test_e11_is_the_situation_of_e9_with_a_first_text_that_cites_only_6c():
    e11 = scenario_by_name("E11")
    assert e11.situation == scenario_by_name("E9").situation == ("outbound", True, True)
    assert e11.expected_first_code == "missing_section" and e11.expected_from_model is True
    assert len(e11.model_texts) == 2
    first, second = e11.model_texts
    assert "{6(c)}" in first and "{6(a)(3)}" not in first and "{6(a)(3)}" in second


def test_e11_first_text_passes_the_old_guardrail_and_the_new_one_rejects_it():
    from app.explain_guardrail import check_explanation

    e11 = scenario_by_name("E11")
    situation = Situation(*e11.situation)
    passages = FileRetriever(LAW_FILE).search(search_query(situation), MAX_PASSAGES)
    first = _with_markers(e11.model_texts[0], passages)
    assert check_explanation(first, passages).ok  # the old call, without the situation
    assert check_explanation(first, passages, situation).code == "missing_section"


def test_e11_runs_offline_first_try_no_then_correct():
    result = runner.run_explanation(scenario_by_name("E11"))
    assert result.passed, result.failures
    assert result.details["first_try"] is False and result.details["first_code"] == "missing_section"
    assert result.scores["final_correct"] == 1 and result.details["from_model"] == 1
