"""The health wait at the start of deploy/smoke_test.sh (step 18.7), with a FAKE curl and a FAKE python.

The services were just restarted, so the script first waits up to 30 seconds for trips-service to answer.
"""

import re

import pytest

from tests.test_smoke_script import OK_SEQ, SCRIPT, Instance, clean_output, failure_lines

HEALTH_URL = "http://127.0.0.1:8000/health"


@pytest.fixture
def instance(tmp_path):
    return Instance(tmp_path)


def health_calls(instance) -> list[str]:
    return [line for line in instance.calls.read_text().splitlines() if line.startswith("health ")]


def test_the_script_waits_for_the_health_check_of_trips_service_on_127_0_0_1(instance):
    result = instance.run()
    assert result.returncode == 0, result.stdout + result.stderr
    calls = health_calls(instance)
    assert len(calls) == 1 and calls[0].endswith(HEALTH_URL)


def test_the_wait_comes_before_anything_is_made(instance):
    assert instance.run().returncode == 0
    lines = instance.calls.read_text().splitlines()
    health_at = next(i for i, line in enumerate(lines) if line.startswith("health "))
    first_python = next(i for i, line in enumerate(lines) if line.startswith("python "))
    assert health_at < first_python


def test_the_default_wait_is_30_seconds():
    text = SCRIPT.read_text()
    assert re.search(r'HEALTH_LIMIT=\$\{SMOKE_HEALTH_LIMIT:-30\}', text)


def test_a_service_that_comes_up_a_little_late_is_waited_for(instance):
    result = instance.run(HEALTH_FAIL_TIMES="2", SMOKE_HEALTH_LIMIT="10")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(health_calls(instance)) == 3  # two refusals, then the answer


def test_a_service_that_never_answers_gives_one_clear_line_and_nothing_is_made(instance):
    result = instance.run(HEALTH_FAIL_TIMES="999", SMOKE_HEALTH_LIMIT="1")
    assert result.returncode == 1
    lines = failure_lines(result)
    assert len(lines) == 1
    assert "health check" in lines[0] and "1 seconds" in lines[0]
    clean_output(result)  # the line of wait_for_health.sh itself is hidden: every line starts with "smoke:"
    assert not any(line.startswith(("python ", "curl ")) for line in instance.calls.read_text().splitlines())


def test_the_wait_is_one_clear_line_in_the_output_of_a_good_run(instance):
    result = instance.run(STATUS_SEQ=OK_SEQ)
    assert "smoke: trips-service is answering" in result.stdout
