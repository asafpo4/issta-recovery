"""deploy/smoke_test.sh (step 18.6), run with FAKE curl and a FAKE python: no service, no database, no network.

The fake python plays app.smoke (create, status, cleanup). The fake curl plays the webhook of trips-service.
Both write down how they were called. The script is told where they are with SMOKE_PYTHON and PATH.
"""

import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "deploy" / "smoke_test.sh"
KEY = "fake-webhook-key-0123456789abcdef"
# What a real failing command might print. None of it may reach the output of the script.
NOISE = f"Traceback postgresql://u:pw@db/x someone@example.com smoke@example.invalid {KEY}"

FAKE_PYTHON = """#!/bin/bash
echo "python $*" >> "$CALLS"
cmd=$3
echo "cwd $PWD" >> "$CALLS"
if [ "$PY_FAIL" = "$cmd" ]; then echo "__NOISE__"; echo "__NOISE__" >&2; exit 1; fi
case "$cmd" in
  create) echo "SMK001 D 2027-10-05T12:00:00Z" ;;
  cleanup)
    n=$(cat "$ROOT/cleanup_n" 2>/dev/null || echo 0)
    echo $((n + 1)) > "$ROOT/cleanup_n"
    if [ "$n" = 0 ] && [ -n "$FIRST_CLEANUP" ]; then echo "$FIRST_CLEANUP"; else echo "removed 0"; fi ;;
  status)
    if [ -n "$SLOW" ]; then touch "$ROOT/in_status"; sleep 30; fi
    n=$(cat "$ROOT/status_n" 2>/dev/null || echo 0)
    echo $((n + 1)) > "$ROOT/status_n"
    IFS='|' read -r -a lines <<< "$STATUS_SEQ"
    last=$(( ${#lines[@]} - 1 ))
    [ "$n" -gt "$last" ] && n=$last
    echo "${lines[$n]}" ;;
esac
""".replace("__NOISE__", NOISE)

FAKE_CURL = """#!/bin/bash
if [[ "$*" == *"/health"* ]]; then  # the health wait of step 18.7: no stdin, written down apart from the webhook
  echo "health $*" >> "$CALLS"
  n=$(cat "$ROOT/health_n" 2>/dev/null || echo 0)
  echo $((n + 1)) > "$ROOT/health_n"
  if [ "$n" -lt "${HEALTH_FAIL_TIMES:-0}" ]; then exit 22; fi
  exit 0
fi
echo "curl $*" >> "$CALLS"
cat > "$ROOT/curl_stdin"
if [ -n "$CURL_FAIL" ]; then echo "__NOISE__"; echo "__NOISE__" >&2; exit 7; fi
printf '%s' "${CURL_CODE:-202}"
""".replace("__NOISE__", NOISE)

OK_SEQ = "case=none email=none|case=OFFERED email=none|case=OFFERED email=SKIPPED"


class Instance:
    def __init__(self, root: Path):
        self.root = root
        self.app = root / "issta"
        self.calls = root / "calls"
        trips = self.app / "services" / "trips-service"
        trips.mkdir(parents=True)
        (trips / ".env").write_text(f"APP_ENV=aws\nWEBHOOK_KEY={KEY}\nSES_VERIFIED_TO=someone@example.com\n")
        self.bin = root / "bin"
        self.bin.mkdir()
        for name, body in (("python-fake", FAKE_PYTHON), ("curl", FAKE_CURL)):
            path = self.bin / name
            path.write_text(body)
            path.chmod(0o755)

    def env(self, **extra) -> dict:
        return {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.root),
            "ISSTA_DIR": str(self.app),
            "SMOKE_PYTHON": str(self.bin / "python-fake"),
            "SMOKE_LIMIT": "3",
            "SMOKE_INTERVAL": "0",
            "CALLS": str(self.calls),
            "ROOT": str(self.root),
            "STATUS_SEQ": OK_SEQ,
            **extra,
        }

    def run(self, **extra) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(SCRIPT)], env=self.env(**extra), capture_output=True, text=True, timeout=60
        )

    def called(self) -> list[str]:
        return [line for line in self.calls.read_text().splitlines() if not line.startswith("cwd ")]

    def python_commands(self) -> list[str]:
        return [line.split()[3] for line in self.called() if line.startswith("python ")]


@pytest.fixture
def instance(tmp_path):
    return Instance(tmp_path)


def clean_output(result: subprocess.CompletedProcess):
    text = result.stdout + result.stderr
    for secret in (KEY, "someone@example.com", "smoke@example.invalid", "postgresql://", "Traceback"):
        assert secret not in text
    for line in text.splitlines():
        assert line.startswith("smoke:"), line  # every line the script prints is its own


def failure_lines(result: subprocess.CompletedProcess) -> list[str]:
    return [line for line in (result.stdout + result.stderr).splitlines() if line.startswith("smoke: FAIL")]


# ---- the success path ----


def test_all_checks_pass_exit_0(instance):
    result = instance.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "smoke: OK" in result.stdout
    assert failure_lines(result) == []
    clean_output(result)


def test_order_is_clean_create_send_poll_check_clean(instance):
    assert instance.run().returncode == 0
    commands = instance.python_commands()
    assert commands[:2] == ["cleanup", "create"]  # an old crash is cleaned before anything is made
    assert commands[-1] == "cleanup"  # the trap
    assert set(commands[2:-1]) == {"status"}
    calls = instance.called()
    curl_at = next(i for i, line in enumerate(calls) if line.startswith("curl "))
    create_at = next(i for i, line in enumerate(calls) if line == "python -m app.smoke create")
    first_status = next(i for i, line in enumerate(calls) if line == "python -m app.smoke status")
    assert create_at < curl_at < first_status


def test_the_webhook_is_sent_to_127_0_0_1_only_with_the_cnl_body(instance):
    assert instance.run().returncode == 0
    curl = next(line for line in instance.called() if line.startswith("curl "))
    assert "http://127.0.0.1:8000/webhooks/airline" in curl
    assert curl.count("http://") == 1
    for part in ('"type":"CNL"', '"flight_number":"SMK001"', '"direction":"D"', '"scheduled_time":"2027-10-05T12:00:00Z"', '"notice_at":'):
        assert part in curl
    assert "Content-Type: application/json" in curl


def test_the_key_goes_in_the_header_but_never_on_the_command_line(instance):
    assert instance.run().returncode == 0
    assert (instance.root / "curl_stdin").read_text().strip() == f"X-Webhook-Key: {KEY}"
    assert KEY not in instance.calls.read_text()  # ps would show a key given in an argument


def test_the_python_runs_in_the_trips_service_folder(instance):
    assert instance.run().returncode == 0
    cwds = {line for line in instance.calls.read_text().splitlines() if line.startswith("cwd ")}
    assert cwds == {f"cwd {instance.app / 'services' / 'trips-service'}"}


def test_the_default_python_is_the_venv_of_trips_service():
    text = SCRIPT.read_text()
    assert "TRIPS_DIR=$APP/services/trips-service" in text
    assert "$TRIPS_DIR/.venv/bin/python" in text


def test_an_end_state_of_contact_is_also_good(instance):
    result = instance.run(STATUS_SEQ="case=OPEN email=none|case=CONTACT email=none|case=CONTACT email=SKIPPED")
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_email_may_show_up_a_little_after_the_case(instance):
    result = instance.run(STATUS_SEQ="case=OFFERED email=none|case=OFFERED email=none|case=OFFERED email=SKIPPED")
    assert result.returncode == 0


# ---- the failure paths: each exits 1, prints one clear line, cleans up ----


def assert_failed(instance, result, *, words: str, cleaned: bool = True):
    assert result.returncode == 1, result.stdout + result.stderr
    lines = failure_lines(result)
    assert len(lines) == 1, lines
    assert words in lines[0]
    clean_output(result)
    if cleaned:
        assert instance.python_commands()[-1] == "cleanup"


def test_a_wrong_answer_code_fails(instance):
    for code in ("200", "401", "502", "000"):
        (instance.root / "cleanup_n").unlink(missing_ok=True)
        result = instance.run(CURL_CODE=code)
        assert_failed(instance, result, words=f"answered {code}")
        assert "status" not in instance.python_commands()


def test_a_webhook_that_cannot_be_reached_fails(instance):
    result = instance.run(CURL_FAIL="1")
    assert_failed(instance, result, words="webhook")


def test_a_case_that_never_ends_fails_after_the_limit(instance):
    start = time.monotonic()
    result = instance.run(STATUS_SEQ="case=OPEN email=none", SMOKE_LIMIT="1", SMOKE_INTERVAL="0.2")
    assert_failed(instance, result, words="no end state")
    assert 1 <= time.monotonic() - start < 10


def test_a_case_that_ends_but_has_no_email_status_fails(instance):
    result = instance.run(STATUS_SEQ="case=OFFERED email=none", SMOKE_LIMIT="1", SMOKE_INTERVAL="0.2")
    assert_failed(instance, result, words="email")


@pytest.mark.parametrize("email", ["SENT", "SENDING", "RETRY", "FAILED"])
def test_an_email_status_other_than_skipped_fails(instance, email):
    result = instance.run(STATUS_SEQ=f"case=OFFERED email={email}")
    assert_failed(instance, result, words=f"email was {email}")


def test_a_sent_email_fails_at_once_without_waiting(instance):
    start = time.monotonic()
    result = instance.run(STATUS_SEQ="case=OFFERED email=SENT", SMOKE_LIMIT="60")
    assert result.returncode == 1
    assert time.monotonic() - start < 10


def test_create_that_fails_still_cleans_and_sends_nothing(instance):
    result = instance.run(PY_FAIL="create")
    assert_failed(instance, result, words="create")
    assert not any(line.startswith("curl ") for line in instance.called())


def test_a_missing_webhook_key_fails_before_anything_is_made(instance):
    (instance.app / "services" / "trips-service" / ".env").write_text("APP_ENV=aws\n")
    result = instance.run()
    assert_failed(instance, result, words="WEBHOOK_KEY", cleaned=False)
    assert not instance.calls.exists()  # nothing was made, so nothing is cleaned and nothing is sent


def test_a_missing_env_file_fails(instance):
    (instance.app / "services" / "trips-service" / ".env").unlink()
    result = instance.run()
    assert_failed(instance, result, words=".env", cleaned=False)
    assert not instance.calls.exists()


def test_a_status_call_that_fails_is_a_failure(instance):
    result = instance.run(PY_FAIL="status")
    assert_failed(instance, result, words="status")


# ---- the leftovers of an earlier crash, and the trap ----


def test_data_from_an_earlier_crash_is_cleaned_first(instance):
    result = instance.run(FIRST_CLEANUP="removed 1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "smoke: an earlier run left smoke data: cleaned" in result.stdout
    assert instance.python_commands()[:2] == ["cleanup", "create"]


def test_a_first_cleanup_that_fails_stops_before_create(instance):
    result = instance.run(PY_FAIL="cleanup")
    assert result.returncode == 1
    assert "create" not in instance.python_commands()
    clean_output(result)


def test_a_final_cleanup_that_fails_makes_the_run_fail(instance):
    # The first cleanup works, the last one (the trap) does not: all checks passed, but data may be left.
    fake = instance.bin / "python-fake"
    fake.write_text(
        FAKE_PYTHON.replace(
            'if [ "$PY_FAIL" = "$cmd" ]',
            'if [ "$cmd" = cleanup ] && [ -f "$ROOT/cleanup_n" ] && [ "$(cat "$ROOT/cleanup_n")" -ge 1 ]; then echo "$NOISE_LINE" >&2; exit 1; fi\n'
            'if [ "$PY_FAIL" = "$cmd" ]',
        )
    )
    result = instance.run(NOISE_LINE=NOISE)
    assert result.returncode == 1
    assert "smoke: FAIL cleanup" in result.stdout + result.stderr
    clean_output(result)


def test_ctrl_c_runs_the_cleanup(instance):
    process = subprocess.Popen(
        ["bash", str(SCRIPT)],
        env=instance.env(SLOW="1", SMOKE_LIMIT="60"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    marker = instance.root / "in_status"
    deadline = time.monotonic() + 20
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert marker.exists(), "the script never reached the polling"
    os.killpg(process.pid, signal.SIGINT)  # what Ctrl+C sends: the whole group
    out, err = process.communicate(timeout=20)
    assert process.returncode != 0
    assert instance.python_commands()[-1] == "cleanup"
    assert instance.python_commands().count("cleanup") == 2
    clean_output(subprocess.CompletedProcess([], process.returncode, out, err))


def test_a_terminate_signal_also_runs_the_cleanup(instance):
    process = subprocess.Popen(
        ["bash", str(SCRIPT)],
        env=instance.env(SLOW="1", SMOKE_LIMIT="60"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    marker = instance.root / "in_status"
    deadline = time.monotonic() + 20
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert marker.exists()
    os.killpg(process.pid, signal.SIGTERM)
    process.communicate(timeout=20)
    assert process.returncode != 0
    assert instance.python_commands()[-1] == "cleanup"


# ---- the file itself ----


def test_the_script_is_strict_and_executable():
    text = SCRIPT.read_text()
    assert text.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in text
    assert os.access(SCRIPT, os.X_OK)


def test_the_script_talks_to_127_0_0_1_only():
    text = SCRIPT.read_text()
    urls = re.findall(r"https?://[^\s\"']+", text)
    assert urls and all(url.startswith("http://127.0.0.1:") for url in urls)


def test_the_script_never_sources_or_echoes_the_env_file():
    text = SCRIPT.read_text()
    assert "source " not in text and ". \"$" not in text
    assert "set -x" not in text and "bash -x" not in text


def test_bash_accepts_the_syntax():
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck is not installed here; CI runs it")
def test_shellcheck_is_clean():
    result = subprocess.run(["shellcheck", str(SCRIPT)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout
