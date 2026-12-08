"""deploy/deploy.sh (step 13.3), run with FAKE system commands: nothing is installed, started or called.

sudo, aws, docker, curl, uv and cloud-init are small scripts that only write down how they were called.
The fake sudo never runs the command it is given.
"""

import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[3] / "deploy"
SERVICES = ["trips-service", "suppliers-sim", "agent-service"]
VALUES = {
    "EC2_HOST": "203.0.113.7",
    "POSTGRES_PASSWORD": "pg-password-0123456789",
    "WEBHOOK_KEY": "webhook-key-0123456789",
    "INTERNAL_KEY": "internal-key-0123456789",
    "DEMO_KEY": "demo-key-0123456789abcd",
    "SES_VERIFIED_TO": "someone@example.com",
    "LANGFUSE_PUBLIC_KEY": "pk-lf-0000",
    "LANGFUSE_SECRET_KEY": "sk-lf-0000",
    "LANGFUSE_HOST": "https://us.cloud.langfuse.com",
    "RAGFLOW_URL": "http://10.20.30.40:9380",
    "RAGFLOW_API_KEY": "ragflow-test-key-0123456789",
    "RAGFLOW_DATASET_ID": "0123456789abcdef0123456789abcdef",
}
# What a real failing command might print. None of it may reach the output of the deploy.
NOISE = "AccessDenied arn:aws:iam::123456789012:role/x someone@example.com 203.0.113.7"

WATCHER_CODE = "def lambda_handler(event, context):\n    return {}\n"
# What update-function-code really answers with: the environment variables (the key) and the ARN (the account ID).
LAMBDA_KEY = "fake-lambda-webhook-key-999"
LAMBDA_ARN = "arn:aws:lambda:us-east-1:999999999999:function:asaf-issta-flight-watcher"

# $FAIL_ON: a fake fails when its command line matches this pattern.
FAKE = """#!/bin/bash
echo "$(basename "$0") $*" >> "$CALLS"
env >> "$SEEN_ENV"
if [ -n "$FAIL_ON" ] && [[ "$(basename "$0") $*" =~ $FAIL_ON ]]; then
  echo "__NOISE__"; echo "__NOISE__" >&2; exit 1
fi
"""


class Machine:
    def __init__(self, root: Path):
        self.app = root / "issta"
        self.home = root / "home"
        self.calls = root / "calls"
        self.seen_env = root / "seen_env"
        self.log = root / "deploy.log"
        self.bin = root / "bin"
        shutil.copytree(DEPLOY, self.app / "deploy")
        for service in SERVICES:
            (self.app / "services" / service).mkdir(parents=True)
        watcher = self.app / "lambdas" / "flight-watcher"
        watcher.mkdir(parents=True)
        (watcher / "handler.py").write_text(WATCHER_CODE)
        for name in ("sudo", "aws", "docker", "curl", "unzip", "cloud-init"):
            self.fake(self.bin / name)
        self.fake(self.home / ".local" / "bin" / "uv", 'if [ "$1" = --version ]; then echo "uv 0.13.6"; fi\n')
        # The health check of the agent reads the body.
        self.fake(self.bin / "curl", """echo '{"status":"ok","consumer":"running"}'\n""")

    def fake(self, path: Path, extra: str = ""):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(FAKE.replace("__NOISE__", NOISE) + extra)
        path.chmod(0o755)

    def deploy(self, fail_on: str = "", values: dict = VALUES):
        env = {
            **values,
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.home),
            "ISSTA_DIR": str(self.app),
            "ISSTA_LOG": str(self.log),
            "CALLS": str(self.calls),
            "SEEN_ENV": str(self.seen_env),
            "FAIL_ON": fail_on,
            "ISSTA_APT_PAUSE": "0",
        }
        return subprocess.run(
            ["bash", str(self.app / "deploy" / "deploy.sh")], env=env, capture_output=True, text=True, timeout=60
        )

    def called(self) -> list[str]:
        return self.calls.read_text().splitlines()


@pytest.fixture
def machine(tmp_path):
    return Machine(tmp_path)


def no_secrets(text: str):
    for value in VALUES.values():
        assert value not in text
    assert "123456789012" not in text


def test_a_deploy_does_the_steps_in_order(machine):
    result = machine.deploy()
    assert result.returncode == 0, result.stdout + result.stderr
    calls = machine.called()

    def first(text):
        return next(i for i, line in enumerate(calls) if text in line)

    order = [
        "cloud-init status --wait",
        "get-queue-url --region us-east-1 --queue-name asaf-issta-jobs",
        "--queue-name asaf-issta-jobs-dlq",
        "up -d --wait",
        "uv sync --locked --no-dev",
        "daemon-reload",
        "systemctl restart asaf-issta-suppliers.service",
        "http://127.0.0.1:8002/health",
        "systemctl start asaf-issta-seed.service",
    ]
    assert [first(text) for text in order] == sorted(first(text) for text in order)
    assert sum("uv sync" in line for line in calls) == 3
    no_secrets(result.stdout + result.stderr)
    assert (machine.app / "services" / "trips-service" / ".env").stat().st_mode & 0o777 == 0o600
    assert machine.log.stat().st_mode & 0o777 == 0o600


def test_nothing_is_installed_when_everything_is_there(machine):
    assert machine.deploy().returncode == 0
    assert not any("apt-get" in line for line in machine.called())


def test_a_second_run_works_too(machine):
    assert machine.deploy().returncode == 0
    assert machine.deploy().returncode == 0


def test_a_missing_package_is_installed_without_questions(machine):
    # "docker compose version" fails: the plugin is not there.
    assert machine.deploy(fail_on="docker compose version").returncode == 0
    install = next(line for line in machine.called() if " install " in line and "apt-get" in line)
    assert "DEBIAN_FRONTEND=noninteractive" in install and "NEEDRESTART_MODE=a" in install
    assert "DPkg::Lock::Timeout=" in install and " -y " in install
    assert "docker-compose-v2" in install and "unzip" not in install


def test_every_sudo_is_non_interactive(machine):
    assert machine.deploy(fail_on="docker compose version").returncode == 0
    assert all(line.startswith("sudo -n ") for line in machine.called() if line.startswith("sudo"))


def test_secrets_are_on_no_command_line_and_in_no_other_program(machine):
    assert machine.deploy(fail_on="docker compose version").returncode == 0
    no_secrets(machine.calls.read_text())
    no_secrets(machine.seen_env.read_text())  # the installers and tools do not even inherit them


@pytest.mark.parametrize(
    "fail_on, step",
    [
        ("docker compose version|apt-get", "install packages"),
        ("--queue-name asaf-issta-jobs-dlq", "queues"),
        ("up -d --wait", "Postgres"),
        ("uv sync", "dependencies of"),
        ("daemon-reload", "systemd units"),
        ("systemctl restart", "systemd units"),
        ("systemctl start asaf-issta-seed", "seed"),
    ],
)
def test_a_failure_stops_the_deploy_and_prints_nothing_private(machine, fail_on, step):
    result = machine.deploy(fail_on=fail_on)
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert f"deploy: FAILED at step: {step}" in output
    no_secrets(output)
    if step != "seed":
        assert not any("start asaf-issta-seed" in line for line in machine.called())


def test_a_missing_value_stops_before_anything_runs(machine):
    result = machine.deploy(values={k: v for k, v in VALUES.items() if k != "DEMO_KEY"})
    assert result.returncode != 0
    assert "DEMO_KEY" in result.stdout + result.stderr
    assert not machine.calls.exists()
    no_secrets(result.stdout + result.stderr)


def test_the_scripts_never_trace_and_pass_no_secret_as_an_argument():
    for name in ("deploy.sh", "write_env.sh", "wait_for_health.sh"):
        code = "\n".join(l for l in (DEPLOY / name).read_text().splitlines() if not l.lstrip().startswith("#"))
        assert "set -x" not in code and "xtrace" not in code and "bash -x" not in code, name


def answering_lambda(machine, exit_code: int):
    """The fake aws prints the key and the ARN on BOTH streams for a lambda call, then ends with exit_code."""
    text = f"Environment WEBHOOK_KEY={LAMBDA_KEY} FunctionArn={LAMBDA_ARN}"
    machine.fake(
        machine.bin / "aws",
        f'if [ "$1" = lambda ]; then echo "{text}"; echo "{text}" >&2; exit {exit_code}; fi\n',
    )


def nothing_from_the_lambda(text: str):
    assert LAMBDA_KEY not in text
    assert "arn:aws" not in text
    assert "999999999999" not in text


def test_the_watcher_is_updated_after_the_health_checks_and_the_seed(machine):
    answering_lambda(machine, 0)
    result = machine.deploy()
    assert result.returncode == 0, result.stdout + result.stderr
    calls = machine.called()

    def first(text):
        return next(i for i, line in enumerate(calls) if text in line)

    update = first("aws lambda update-function-code")
    assert update > first("systemctl start asaf-issta-seed.service") > first("http://127.0.0.1:8002/health")
    assert "--region us-east-1 --function-name asaf-issta-flight-watcher --zip-file fileb://" in calls[update]
    # The zip that was sent holds the handler of this commit, at its root, and nothing else.
    with zipfile.ZipFile(calls[update].split("fileb://")[1]) as sent:
        assert sent.namelist() == ["handler.py"]
        assert sent.read("handler.py").decode() == WATCHER_CODE


@pytest.mark.parametrize("exit_code", [0, 254])  # 254: what the AWS CLI returns for an error of the service
def test_the_answer_of_the_update_is_kept_nowhere(machine, exit_code):
    answering_lambda(machine, exit_code)
    result = machine.deploy()
    assert (result.returncode == 0) == (exit_code == 0)
    nothing_from_the_lambda(result.stdout + result.stderr)
    nothing_from_the_lambda(machine.log.read_text())
    no_secrets(result.stdout + result.stderr)


def test_a_failed_update_fails_the_deploy_and_says_how_to_see_why(machine):
    answering_lambda(machine, 254)  # a missing function ends like this too
    result = machine.deploy()
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert "deploy: the flight watcher was not updated" in output
    assert "run on the instance: aws lambda update-function-code" in output
    assert "--query LastModified" in output  # running it by hand must not print the variables either
    assert "deploy: FAILED at step: flight watcher" in output
    assert "deploy: done" not in output


def test_the_watcher_is_not_touched_when_the_seed_fails(machine):
    assert machine.deploy(fail_on="systemctl start asaf-issta-seed").returncode != 0
    assert not any("lambda" in line for line in machine.called())


RAGFLOW_NAMES = ["RAGFLOW_URL", "RAGFLOW_API_KEY", "RAGFLOW_DATASET_ID"]


def no_ragflow_value(text: str):
    for name in RAGFLOW_NAMES:
        assert VALUES[name] not in text
    assert "10.20.30.40" not in text


def test_the_ragflow_values_reach_the_agent_file_and_nothing_else(machine):
    result = machine.deploy()
    assert result.returncode == 0, result.stdout + result.stderr
    written = (machine.app / "services" / "agent-service" / ".env").read_text().splitlines()
    for name in RAGFLOW_NAMES:
        assert f"{name}={VALUES[name]}" in written
    for text in (result.stdout + result.stderr, machine.log.read_text(), machine.calls.read_text()):
        no_ragflow_value(text)
    no_ragflow_value(machine.seen_env.read_text())


@pytest.mark.parametrize(
    "change",
    [{"RAGFLOW_API_KEY": ""}, {"RAGFLOW_URL": "http://203.0.113.99:9380"}],
    ids=["partial set", "public address"],
)
def test_a_wrong_ragflow_setting_stops_before_anything_changes(machine, change):
    result = machine.deploy(values={**VALUES, **change})
    output = result.stdout + result.stderr
    assert result.returncode != 0 and "RAGFLOW" in output
    assert not machine.calls.exists()  # no program ran
    assert not machine.log.exists()
    assert not list(machine.app.rglob(".env*"))
    no_ragflow_value(output)
    assert "203.0.113.99" not in output


def test_a_deploy_without_ragflow_works_as_before(machine):
    result = machine.deploy(values={k: v for k, v in VALUES.items() if k not in RAGFLOW_NAMES})
    assert result.returncode == 0, result.stdout + result.stderr
    written = (machine.app / "services" / "agent-service" / ".env").read_text().splitlines()
    for name in RAGFLOW_NAMES:
        assert f"{name}=" in written
