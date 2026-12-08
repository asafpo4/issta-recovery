"""The files in deploy/ (step 13.2): who listens where, and the seed unit that waits for the services.

Only trips-service may be reachable from outside. These tests read the files; they start no unit and no
container. The wait script is run against a tiny server, or a closed port, on 127.0.0.1.
"""

import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[3] / "deploy"
WAIT_SCRIPT = DEPLOY / "wait_for_health.sh"
APP = "/home/ubuntu/issta"
# unit file -> (service folder, the address it listens on, its port)
SERVICES = {
    "asaf-issta-trips.service": ("trips-service", "0.0.0.0", "8000"),
    "asaf-issta-suppliers.service": ("suppliers-sim", "127.0.0.1", "8001"),
    "asaf-issta-agent.service": ("agent-service", "127.0.0.1", "8002"),
}
SEED = "asaf-issta-seed.service"


def values(unit: str, key: str) -> list[str]:
    return re.findall(rf"^{key}=(.*)$", (DEPLOY / unit).read_text(), re.MULTILINE)


def compose() -> str:
    # Without the comment lines, so a word in a comment never passes or fails a test.
    lines = (DEPLOY / "compose.yaml").read_text().splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#"))


# ---------- who listens where ----------


def test_there_are_exactly_these_units():
    # A new unit or a socket unit could open a port: it must be added here on purpose.
    found = {p.name for p in DEPLOY.iterdir() if p.suffix in (".service", ".socket")}
    assert found == {*SERVICES, SEED}


@pytest.mark.parametrize("unit", SERVICES)
def test_each_service_listens_only_where_it_should(unit):
    folder, host, port = SERVICES[unit]
    assert values(unit, "ExecStart") == [
        f"{APP}/services/{folder}/.venv/bin/uvicorn app.main:app --host {host} --port {port}"
    ]
    assert values(unit, "WorkingDirectory") == [f"{APP}/services/{folder}"]
    # uvicorn also reads UVICORN_HOST from the environment: nothing may set the address a second way.
    assert values(unit, "Environment") == [] and values(unit, "EnvironmentFile") == []


@pytest.mark.parametrize("unit", SERVICES)
def test_each_service_restarts_and_starts_at_boot(unit):
    assert values(unit, "User") == ["ubuntu"]
    assert values(unit, "Restart") == ["on-failure"]
    assert values(unit, "RestartSec") == ["5"]
    assert values(unit, "WantedBy") == ["multi-user.target"]


@pytest.mark.parametrize("unit", ["asaf-issta-trips.service", "asaf-issta-suppliers.service"])
def test_services_with_a_database_start_after_docker(unit):
    assert "docker.service" in values(unit, "After")[0].split()


def test_postgres_is_published_on_this_machine_only():
    text = compose()
    ports = re.findall(r"^\s+ports:\n((?:\s+- .*\n?)+)", text, re.MULTILINE)
    assert len(ports) == 1 and text.count("ports:") == 1
    assert [line.strip() for line in ports[0].splitlines()] == ['- "127.0.0.1:5432:5432"']
    assert "network_mode" not in text


def test_compose_runs_only_postgres_and_keeps_its_data():
    text = compose()
    assert re.findall(r"^  (\w[\w-]*):$", text.split("services:")[1].split("\nvolumes:")[0], re.MULTILINE) == ["postgres"]
    assert "image: postgres:17.12" in text
    assert "restart: unless-stopped" in text
    assert "pgdata:/var/lib/postgresql/data" in text
    # The password comes from outside the repo, and a missing one is an error.
    assert re.findall(r"POSTGRES_PASSWORD: (.*)", text) == ["${POSTGRES_PASSWORD:?set POSTGRES_PASSWORD in .env}"]


# ---------- the seed unit ----------


def test_the_seed_waits_for_both_services_before_it_seeds():
    waits = values(SEED, "ExecStartPre")
    assert waits == [
        f"/bin/bash {APP}/deploy/wait_for_health.sh http://127.0.0.1:{port}/health 120" for port in ("8001", "8000")
    ]
    assert values(SEED, "ExecStart") == [f"{APP}/services/trips-service/.venv/bin/python -m app.seed"]
    assert values(SEED, "Type") == ["oneshot"]
    assert values(SEED, "User") == ["ubuntu"]
    assert values(SEED, "WantedBy") == ["multi-user.target"]
    assert values(SEED, "TimeoutStartSec") == ["600"]  # a oneshot has no limit by default
    # No RemainAfterExit: "systemctl start" must run the seed again.
    assert values(SEED, "RemainAfterExit") == []
    for unit in ("asaf-issta-suppliers.service", "asaf-issta-trips.service"):
        assert unit in values(SEED, "After")[0].split()
        assert unit in values(SEED, "Wants")[0].split()


# ---------- the wait script ----------


def wait(url: str, limit: int) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(WAIT_SCRIPT), url, str(limit)], capture_output=True, text=True, timeout=30)


class Health(BaseHTTPRequestHandler):
    failures = 0  # how many requests are answered 500 first

    def do_GET(self):
        status = 500 if type(self).failures > 0 else 200
        type(self).failures -= 1
        self.send_response(status)
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Health)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}/health"
    httpd.shutdown()
    httpd.server_close()


def test_the_wait_ends_at_once_when_the_service_answers(server):
    Health.failures = 0
    assert wait(server, 10).returncode == 0


def test_the_wait_tries_again_until_the_answer_is_200(server):
    Health.failures = 2
    assert wait(server, 20).returncode == 0
    assert Health.failures < 0


def test_the_wait_fails_clearly_after_the_limit():
    url = "http://127.0.0.1:9/health"  # port 9 is closed on this machine
    started = time.monotonic()
    result = wait(url, 2)
    assert result.returncode == 1
    assert result.stderr.strip() == f"wait_for_health: no answer from {url} after 2 seconds"
    assert 2 <= time.monotonic() - started < 15
