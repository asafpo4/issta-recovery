"""The deploy workflow (step 13.5) is read as text: its triggers, its secrets and its safety rules.

Text checks only, so the tests need no YAML library. Nothing here calls GitHub or runs the workflow.
"""

import re
from pathlib import Path

import pytest

WORKFLOW = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "deploy.yaml"

# The thirteen secrets of the runbook (infra/README.md, blocks 13 and 23): twelve for write_env.sh, one for SSH.
SECRETS = {
    "EC2_HOST",
    "EC2_SSH_KEY",
    "POSTGRES_PASSWORD",
    "WEBHOOK_KEY",
    "INTERNAL_KEY",
    "DEMO_KEY",
    "SES_VERIFIED_TO",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_HOST",
    "RAGFLOW_URL",
    "RAGFLOW_API_KEY",
    "RAGFLOW_DATASET_ID",
}


@pytest.fixture(scope="module")
def text():
    return WORKFLOW.read_text()


def top_level_block(text: str, key: str) -> str:
    """The lines under a top-level key (no indent), up to the next top-level key."""
    match = re.search(rf"^{key}:\n((?:[ \t]+.*\n|\n)*)", text, re.MULTILINE)
    assert match, f"no top-level '{key}:' block"
    return match.group(1)


# ---------- triggers ----------


def test_the_workflow_runs_only_on_push_to_main(text):
    on = top_level_block(text, "on")
    assert re.findall(r"^\s+(\w+):$", on, re.MULTILINE) == ["push"]
    branches = re.search(r"branches: \[(.*)\]", on)
    assert branches and [b.strip() for b in branches.group(1).split(",")] == ["main"]


@pytest.mark.parametrize("trigger", ["pull_request", "pull_request_target", "workflow_run", "workflow_dispatch", "schedule"])
def test_no_other_trigger_can_start_a_deploy(text, trigger):
    assert not re.search(rf"^\s*{trigger}\b", text, re.MULTILINE)


# ---------- permissions, concurrency, actions ----------


def test_the_token_can_only_read(text):
    assert top_level_block(text, "permissions").split() == ["contents:", "read"]
    assert "write" not in text.lower().replace("write_env", "").replace("write-", "")


def test_two_deploys_never_run_at_the_same_time(text):
    block = top_level_block(text, "concurrency")
    assert re.search(r"^\s+group: deploy-ec2$", block, re.MULTILINE)
    # false: a deploy that is running finishes; the next one waits in line.
    assert re.search(r"^\s+cancel-in-progress: false$", block, re.MULTILINE)


def test_no_third_party_action_runs(text):
    # Nothing is downloaded from another author: the steps are plain shell and ssh.
    assert "uses:" not in text


# ---------- secrets ----------


def test_only_the_thirteen_expected_secrets_are_read(text):
    assert set(re.findall(r"secrets\.(\w+)", text)) == SECRETS


def test_a_secret_is_only_ever_given_to_an_env_block(text):
    # Every line that mentions a secret must be a plain "NAME: ${{ secrets.NAME }}" line of an env block.
    # So no secret is ever written into a run script, a command line or an expression that could be echoed.
    lines = [line for line in text.splitlines() if "secrets." in line]
    assert lines
    for line in lines:
        assert re.fullmatch(r"\s+([A-Z0-9_]+): \$\{\{ secrets\.\1 \}\}", line), line


def test_no_secret_is_passed_as_a_command_line_argument(text):
    for line in text.splitlines():
        if "secrets." not in line:
            continue
        # Only the env lines above, nothing else: a run line never names a secret.
        assert "run:" not in line and "args:" not in line


def test_the_ssh_key_is_not_given_to_the_deploy_script(text):
    # deploy.sh reads its nine values from the environment; the SSH key is only for the connection.
    prepare = text.split("- name: Prepare the deploy", 1)[1].split("- name:", 1)[0]
    assert "EC2_SSH_KEY" not in prepare


# ---------- the commit and the deploy ----------


def test_the_run_deploys_exactly_its_own_commit(text):
    assert "SHA: ${{ github.sha }}" in text
    assert 'git -C "$APP" reset --quiet --hard "$SHA"' in text
    assert '[ "$(git -C "$APP" rev-parse HEAD)" != "$SHA" ]' in text


def test_the_repository_is_cloned_only_when_missing(text):
    assert 'if [ ! -d "$APP/.git" ]' in text
    assert 'git clone --quiet "https://github.com/$REPO.git" "$APP"' in text
    # A folder that is not a clone is refused, never deleted.
    assert "is not a git clone" in text
    assert "rm -rf" not in text


def test_the_app_folder_is_the_one_of_the_runbook(text):
    assert 'APP=/home/ubuntu/issta' in text


def test_the_deploy_script_is_the_one_that_runs(text):
    assert 'exec bash "$APP/deploy/deploy.sh"' in text


def test_git_is_checked_before_it_is_used(text):
    assert "command -v git" in text


# ---------- ssh and the public log ----------


def test_ssh_is_quiet_and_does_not_show_the_address(text):
    assert "-o LogLevel=ERROR" in text
    assert "-o BatchMode=yes" in text
    assert "-o IdentitiesOnly=yes" in text
    assert "StrictHostKeyChecking=accept-new" in text
    assert "UserKnownHostsFile=" in text


def test_the_script_is_sent_on_stdin_not_as_an_argument(text):
    assert "'bash -s' <" in text


def test_nothing_turns_on_tracing_or_echoes_the_secrets(text):
    assert "set -x" not in text and "xtrace" not in text and "bash -x" not in text
    assert not re.search(r"echo .*\$\{\{ ?secrets", text)
    assert not re.search(r"echo .*\$(EC2_HOST|EC2_SSH_KEY|POSTGRES_PASSWORD|WEBHOOK_KEY|INTERNAL_KEY|DEMO_KEY)\b", text)


def test_the_key_and_the_script_are_removed_at_the_end(text):
    cleanup = text.split("- name: Remove the temporary files", 1)[1]
    assert "if: always()" in cleanup.split("run:", 1)[0]
    for name in ("deploy_key", "remote.sh", "known_hosts"):
        assert name in cleanup


def test_the_job_has_a_time_limit(text):
    assert re.search(r"^\s+timeout-minutes: \d+$", text, re.MULTILINE)


def test_every_secret_of_write_env_is_sent_to_the_instance(text):
    # Reading a secret into the step is not enough: its name must also be in the loop that writes the remote script.
    loop = re.search(r"for name in (.*?); do", text, re.DOTALL)
    assert loop
    assert set(loop.group(1).replace("\\\n", " ").split()) == SECRETS - {"EC2_SSH_KEY"}
