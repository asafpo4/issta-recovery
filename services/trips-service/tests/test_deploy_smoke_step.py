"""The smoke step of the deploy workflow (step 18.7), read as text and run with a FAKE ssh.

Nothing here calls GitHub or a real instance. The run script of the step is cut out of the workflow and executed
with a fake ssh on the PATH, so the red and green behavior of the step is tested, not only its words.
"""

import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

WORKFLOW = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "deploy.yaml"
DEPLOY_STEP = "Run the deploy on the instance"
SMOKE_STEP = "Run the smoke test on the instance"
LAST_STEP = "Remove the temporary files"
NOISE = "Permission denied (publickey) ubuntu@203.0.113.7 AccessDenied arn:aws:iam::123456789012:role/x"


@pytest.fixture(scope="module")
def text():
    return WORKFLOW.read_text()


def step(text: str, name: str) -> str:
    """The text of one step: from its '- name:' line to the next one."""
    start = text.index(f"- name: {name}")
    rest = text[start + 1 :]
    end = rest.find("\n      - name:")
    return rest[: end if end != -1 else len(rest)]


def run_script(text: str) -> str:
    block = step(text, SMOKE_STEP).split("run: |\n", 1)[1]
    return textwrap.dedent(block)


# ---------- where it is ----------


def test_the_smoke_step_comes_after_the_deploy_and_before_the_cleanup(text):
    names = re.findall(r"^      - name: (.*)$", text, re.MULTILINE)
    assert names.index(DEPLOY_STEP) < names.index(SMOKE_STEP) < names.index(LAST_STEP)
    assert names.index(SMOKE_STEP) == names.index(DEPLOY_STEP) + 1


def test_the_key_file_is_still_removed_always_after_the_smoke_step(text):
    assert "if: always()" in step(text, LAST_STEP).split("run:", 1)[0]


def test_the_smoke_step_runs_only_when_the_deploy_succeeded(text):
    # No "if:" on the step: the default is to run only when every step before it passed.
    assert "if:" not in step(text, SMOKE_STEP).split("run:", 1)[0]


# ---------- secrets ----------


def test_the_step_reads_only_the_host_secret(text):
    assert re.findall(r"secrets\.(\w+)", step(text, SMOKE_STEP)) == ["EC2_HOST"]


def test_no_new_secret_in_the_workflow(text):
    from tests.test_deploy_workflow import SECRETS

    assert set(re.findall(r"secrets\.(\w+)", text)) == SECRETS


def test_no_key_is_named_in_the_step(text):
    body = step(text, SMOKE_STEP)
    for name in ("WEBHOOK_KEY", "INTERNAL_KEY", "DEMO_KEY", "POSTGRES_PASSWORD", "EC2_SSH_KEY", "remote.sh"):
        assert name not in body


# ---------- the connection ----------


def options(body: str) -> set[str]:
    return set(re.findall(r"-o ([A-Za-z]+=[^\s\\]+)", body)) | set(re.findall(r'-i "([^"]+)"', body))


def test_it_connects_the_same_way_as_the_deploy_step(text):
    assert options(step(text, SMOKE_STEP)) == options(step(text, DEPLOY_STEP))
    assert "StrictHostKeyChecking=accept-new" in step(text, SMOKE_STEP)
    assert "LogLevel=ERROR" in step(text, SMOKE_STEP)


def test_the_remote_command_is_fixed_and_has_no_secret(text):
    body = step(text, SMOKE_STEP)
    assert "'bash /home/ubuntu/issta/deploy/smoke_test.sh'" in body


def test_the_step_has_a_time_limit(text):
    assert re.search(r"^\s+timeout-minutes: \d+$", step(text, SMOKE_STEP), re.MULTILINE)


# ---------- red means red, and no rollback ----------


def test_the_step_is_strict_and_hides_all_but_the_smoke_lines(text):
    script = run_script(text)
    assert "set -euo pipefail" in script
    assert "grep '^smoke:'" in script
    assert "2>&1" in script  # the error text of ssh is read by grep, so it is dropped, never shown


def test_a_failure_is_not_ignored_and_nothing_is_rolled_back(text):
    body = step(text, SMOKE_STEP)
    assert "continue-on-error" not in body
    assert "exit 1" in run_script(text)
    for word in ("rollback", "reset", "revert", "checkout", "git "):
        assert word not in body.lower()


def test_the_job_does_not_turn_on_tracing(text):
    assert "set -x" not in step(text, SMOKE_STEP)


# ---------- the step run with a fake ssh ----------


class Runner:
    def __init__(self, root: Path, text: str):
        self.root = root
        self.bin = root / "bin"
        self.bin.mkdir()
        self.calls = root / "ssh_calls"
        self.script = run_script(text)

    def fake_ssh(self, output: str, code: int):
        path = self.bin / "ssh"
        path.write_text(f'#!/bin/bash\necho "$*" >> "{self.calls}"\ncat <<\'EOT\'\n{output}\nEOT\nexit {code}\n')
        path.chmod(0o755)

    def run(self) -> subprocess.CompletedProcess:
        env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "RUNNER_TEMP": str(self.root),
            "EC2_HOST": "203.0.113.7",
            "HOME": str(self.root),
        }
        return subprocess.run(
            ["bash", "-c", self.script], env=env, capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL
        )


@pytest.fixture
def runner(tmp_path, text):
    return Runner(tmp_path, text)


def test_a_green_smoke_test_gives_a_green_step_and_shows_only_its_lines(runner):
    runner.fake_ssh(f"{NOISE}\nsmoke: webhook answered 202\nsmoke: OK case OFFERED, email SKIPPED", 0)
    result = runner.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == ["smoke: webhook answered 202", "smoke: OK case OFFERED, email SKIPPED"]
    assert "Permission" not in result.stdout + result.stderr


def test_a_red_smoke_test_gives_a_red_step_with_its_line(runner):
    runner.fake_ssh(f"{NOISE}\nsmoke: FAIL the webhook answered 401, expected 202", 1)
    result = runner.run()
    assert result.returncode == 1
    assert "smoke: FAIL the webhook answered 401, expected 202" in result.stdout
    assert "Permission" not in result.stdout + result.stderr
    assert "203.0.113.7" not in result.stdout + result.stderr


def test_a_connection_failure_is_red_with_one_clear_line_and_no_noise(runner):
    runner.fake_ssh(NOISE, 255)
    result = runner.run()
    assert result.returncode == 1
    lines = [line for line in (result.stdout + result.stderr).splitlines() if line.strip()]
    assert len(lines) == 1 and lines[0].startswith("smoke:")
    assert "203.0.113.7" not in lines[0] and "Permission" not in lines[0]


def test_a_script_that_printed_no_smoke_line_but_exited_0_is_still_green_only_if_ssh_says_so(runner):
    # The exit code of ssh decides, not the text. 0 and no line: green; the script itself prints its OK line.
    runner.fake_ssh("", 0)
    assert runner.run().returncode == 0


def test_ssh_gets_the_fixed_command_and_the_key_file(runner):
    runner.fake_ssh("smoke: OK", 0)
    runner.run()
    call = runner.calls.read_text()
    assert "bash /home/ubuntu/issta/deploy/smoke_test.sh" in call
    assert f"-i {runner.root}/deploy_key" in call
    assert "ubuntu@203.0.113.7" in call  # the fake ssh sees it; the log of the step never does


@pytest.mark.skipif(shutil.which("actionlint") is None, reason="actionlint is not installed here")
def test_actionlint_is_clean():
    result = subprocess.run(["actionlint", str(WORKFLOW)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout
