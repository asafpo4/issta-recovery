#!/usr/bin/env bash
# Local demo runner: starts and stops the whole demo on this laptop.
#
#   scripts/dev.sh start [--seed] [--dry-run]    docker (Postgres, moto) + the three services
#   scripts/dev.sh stop  [--db]   [--dry-run]    stops only what start started
#
# Rules this script keeps:
#   - It never prints the contents of a .env file, a token or a key. It does not even read the .env files
#     (it only checks that they exist and that they contain the line APP_ENV=local).
#   - Every uvicorn gets --host 127.0.0.1 (the demo page shows offer tokens, so it must stay on this machine).
#   - A service is stopped only by its saved process id, checked against its start time and its command line.
#     There is no pkill and no match by name.
#   - It never runs scripts/download_flights.py (network, and it changes a tracked file).

set -u -o pipefail
umask 077  # the .run folder and its files can be read only by this user

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_DIR="$ROOT/.run"   # ignored by git
LOGS="$RUN_DIR/logs"
PIDS="$RUN_DIR/pids"
DOCKER_STARTED="$RUN_DIR/docker_started"

# Start order. suppliers-sim first: the seed sends seat blocks to it. agent-service last: it needs the queue at once.
SERVICES=(suppliers-sim trips-service agent-service)
SYNC_LIMIT_S=120
HEALTH_LIMIT_S=30
STOP_LIMIT_S=10  # agent-service needs up to 10 s to stop its consumer

DRY=0
STARTED_NOW=()  # the services this call started, stopped again if start fails

die() {
  echo "dev.sh: $*" >&2
  exit 1
}

port_of() {
  case "$1" in
    trips-service) echo 8000 ;;
    suppliers-sim) echo 8001 ;;
    agent-service) echo 8002 ;;
    *) die "unknown service $1" ;;
  esac
}

need() {
  command -v "$1" >/dev/null 2>&1 || die "the command '$1' is needed and was not found"
}

# ---------- process helpers ----------

# The start time of a process (field 22 of /proc/PID/stat; the text after the last ")" starts at field 3).
proc_start() {
  sed 's/^.*) //' "/proc/$1/stat" 2>/dev/null | awk '{print $20}'
}

# Alive = it exists and is not a zombie.
alive() {
  [ -d "/proc/$1" ] || return 1
  [ "$(sed 's/^.*) //' "/proc/$1/stat" 2>/dev/null | cut -c1)" != "Z" ]
}

# none = no pid file, stale = the process is gone, foreign = a process with this number that is not ours,
# ours = the saved process id, with the saved start time and an uvicorn command line on the right port.
own_state() {
  local svc=$1 port file pid="" start=""
  port=$(port_of "$svc")
  file="$PIDS/$svc.pid"
  [ -f "$file" ] || { echo none; return; }
  read -r pid start <"$file" || true
  case "$pid" in
    '' | *[!0-9]*) echo stale; return ;;
  esac
  alive "$pid" || { echo stale; return; }
  [ "$(proc_start "$pid")" = "$start" ] || { echo foreign; return; }
  if ! tr '\0' ' ' <"/proc/$pid/cmdline" 2>/dev/null | grep -q "uvicorn.*--port $port"; then
    echo foreign
    return
  fi
  echo ours
}

saved_pid() {
  local pid=""
  read -r pid _ <"$PIDS/$1.pid" || true
  echo "$pid"
}

port_listening() {
  [ -n "$(ss -ltnH "sport = :$1" 2>/dev/null)" ]
}

# ---------- start ----------

check_tools() {
  need docker
  need curl
  need ss
  need setsid
  need uv
  need timeout
  docker info >/dev/null 2>&1 || die "Docker is not running. Start Docker, then run this again."
}

check_env_files() {
  local f svc
  # By name, not with a glob: a glob would silently skip a file that is missing.
  [ -f "$ROOT/.env" ] || die "missing file .env (copy .env.example and fill it in)"
  for svc in "${SERVICES[@]}"; do
    f="services/$svc/.env"
    [ -f "$ROOT/$f" ] || die "missing file $f (copy its .env.example and fill it in)"
  done
  for svc in "${SERVICES[@]}"; do
    # grep -q prints nothing: the file is never shown.
    grep -Eq '^APP_ENV=local[[:space:]]*$' "$ROOT/services/$svc/.env" ||
      die "services/$svc/.env must contain the line APP_ENV=local. The demo runs only in local mode."
  done
}

docker_running_services() {
  (cd "$ROOT" && docker compose ps --status running --services 2>/dev/null)
}

check_ports() {
  local svc port running
  running=$(docker_running_services)
  for svc in "${SERVICES[@]}"; do
    port=$(port_of "$svc")
    if port_listening "$port" && [ "$(own_state "$svc")" != "ours" ]; then
      die "port $port is already in use by something that is not ours. Nothing was started."
    fi
  done
  if port_listening 5432 && ! grep -qx postgres <<<"$running"; then
    die "port 5432 is already in use by something that is not our Postgres container. Nothing was started."
  fi
  if port_listening 5000 && ! grep -qx moto <<<"$running"; then
    die "port 5000 is already in use by something that is not our moto container. Nothing was started."
  fi
}

# Retry a command every half second, up to $1 seconds.
wait_for() {
  local limit=$1 waited=0
  shift
  while ! "$@"; do
    [ "$waited" -ge $((limit * 2)) ] && return 1
    sleep 0.5
    waited=$((waited + 1))
  done
  return 0
}

moto_answers() {
  [ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 1 http://127.0.0.1:5000/ 2>/dev/null)" != "000" ]
}

start_docker() {
  local running svc
  running=$(docker_running_services)
  for svc in postgres moto; do
    # Remember what WE brought up, so stop leaves a container that was already running alone.
    if ! grep -qx "$svc" <<<"$running" && ! grep -qx "$svc" "$DOCKER_STARTED" 2>/dev/null; then
      echo "$svc" >>"$DOCKER_STARTED"
    fi
  done
  (cd "$ROOT" && docker compose up -d --wait --wait-timeout 60 postgres moto) >"$LOGS/docker.log" 2>&1 ||
    die "docker compose could not start Postgres and moto (see .run/logs/docker.log)"
  wait_for "$HEALTH_LIMIT_S" moto_answers || die "moto does not answer on 127.0.0.1:5000"
  # The ports come from the root .env: they must be the ones the services expect, on this machine only.
  [ "$(cd "$ROOT" && docker compose port postgres 5432 2>/dev/null)" = "127.0.0.1:5432" ] ||
    die "Postgres must be published on 127.0.0.1:5432 (check POSTGRES_PORT in the root .env)"
  [ "$(cd "$ROOT" && docker compose port moto 5000 2>/dev/null)" = "127.0.0.1:5000" ] ||
    die "moto must be published on 127.0.0.1:5000 (check MOTO_PORT in the root .env)"
  echo "docker: Postgres and moto are up"
}

# One quick health check. agent-service answers 200 also while its consumer is "waiting_for_queue":
# it is ready only when the consumer is "running".
service_ready() {
  local svc=$1 port body
  port=$(port_of "$svc")
  body=$(curl -fsS --max-time 1 "http://127.0.0.1:$port/health" 2>/dev/null) || return 1
  if [ "$svc" = "agent-service" ]; then
    grep -q '"consumer":"running"' <<<"$body"
  fi
}

# Waits for the health check, and stops waiting at once if the process died.
wait_ready() {
  local svc=$1 limit=$2 waited=0 pid
  pid=$(saved_pid "$svc")
  while ! service_ready "$svc"; do
    if [ -n "$pid" ] && ! alive "$pid"; then
      return 1
    fi
    [ "$waited" -ge $((limit * 2)) ] && return 1
    sleep 0.5
    waited=$((waited + 1))
  done
  return 0
}

fail_start() {
  local svc
  echo "dev.sh: $*" >&2
  for svc in "${STARTED_NOW[@]+"${STARTED_NOW[@]}"}"; do
    stop_service "$svc" >&2
  done
  echo "dev.sh: what this call started was stopped again." >&2
  exit 1
}

start_service() {
  local svc=$1 port dir pid
  port=$(port_of "$svc")
  dir="$ROOT/services/$svc"

  case "$(own_state "$svc")" in
    ours)
      if wait_ready "$svc" "$HEALTH_LIMIT_S"; then
        echo "$svc: already running (port $port)"
        return 0
      fi
      fail_start "$svc is running but does not answer. Run 'scripts/dev.sh stop' first (log: .run/logs/$svc.log)."
      ;;
    stale | foreign) rm -f "$PIDS/$svc.pid" ;;
  esac

  # The environment is installed first, with its own limit, so the start below is only the start.
  echo "$svc: uv sync --frozen ..."
  if ! (cd "$dir" && timeout "$SYNC_LIMIT_S" uv sync --frozen) >"$LOGS/$svc-sync.log" 2>&1; then
    fail_start "uv sync --frozen failed or took longer than ${SYNC_LIMIT_S}s for $svc (see .run/logs/$svc-sync.log)"
  fi
  [ -x "$dir/.venv/bin/uvicorn" ] || fail_start "$svc has no .venv/bin/uvicorn after the sync"

  # uvicorn is started directly (not through "uv run", which would leave a second process), in its own
  # process group (setsid), so the saved pid IS uvicorn. env -u: no AWS settings of this shell reach the
  # service (it passes dummy keys to moto in code, and never reads an AWS profile).
  pid=$(
    cd "$dir" || exit 1
    env -u AWS_PROFILE -u AWS_DEFAULT_PROFILE -u AWS_ACCESS_KEY_ID -u AWS_SECRET_ACCESS_KEY -u AWS_SESSION_TOKEN \
      setsid nohup .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "$port" \
      >"$LOGS/$svc.log" 2>&1 </dev/null &
    echo $!
  )
  [ -n "$pid" ] || fail_start "$svc could not be started"
  echo "$pid $(proc_start "$pid")" >"$PIDS/$svc.pid"
  STARTED_NOW+=("$svc")

  wait_ready "$svc" "$HEALTH_LIMIT_S" || fail_start "$svc did not become ready within ${HEALTH_LIMIT_S}s (see .run/logs/$svc.log)"
  [ "$(own_state "$svc")" = "ours" ] || fail_start "$svc: the saved process is not uvicorn on port $port"
  # The process that holds the port must be the saved one: no orphan, no other server.
  if [ "$(ss -ltnpH "sport = :$port" 2>/dev/null | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u)" != "$pid" ]; then
    fail_start "$svc: the port $port is held by a process other than the saved one"
  fi
  echo "$svc: ready (port $port, pid $pid)"
}

# Every service must listen on 127.0.0.1 only.
check_listen_addresses() {
  local svc port bad
  for svc in "${SERVICES[@]}"; do
    port=$(port_of "$svc")
    bad=$(ss -ltnH "sport = :$port" | awk '{print $4}' | grep -vxF "127.0.0.1:$port" || true)
    [ -z "$bad" ] || fail_start "$svc listens on more than 127.0.0.1 (port $port)"
  done
}

count_flights() {
  curl -s --max-time 5 http://127.0.0.1:8000/demo | grep -c 'class="flight"' || true
}

SEED_COMMAND="cd services/trips-service && uv run python -m app.seed"

run_seed() {
  echo "seed: running (add-only, safe to repeat) ..."
  (
    cd "$ROOT/services/trips-service" || exit 1
    env -u AWS_PROFILE -u AWS_DEFAULT_PROFILE -u AWS_ACCESS_KEY_ID -u AWS_SECRET_ACCESS_KEY -u AWS_SESSION_TOKEN \
      .venv/bin/python -m app.seed
  ) || fail_start "the seed failed (the output is above). Bookings already stored stay; the seed is safe to run again."
}

cmd_start() {
  local want_seed=0 arg svc flights
  for arg in "$@"; do
    case "$arg" in
      --seed) want_seed=1 ;;
      --dry-run) DRY=1 ;;
      *) die "unknown option '$arg' (usage: scripts/dev.sh start [--seed] [--dry-run])" ;;
    esac
  done

  check_tools
  check_env_files
  check_ports

  if [ "$DRY" = 1 ]; then
    echo "[dry-run] the checks passed: docker runs, the .env files exist with APP_ENV=local, the ports are free or ours"
    echo "[dry-run] docker compose up -d --wait postgres moto, then wait for moto on 127.0.0.1:5000"
    for svc in "${SERVICES[@]}"; do
      echo "[dry-run] $svc: state of the saved process is '$(own_state "$svc")'; uv sync --frozen (limit ${SYNC_LIMIT_S}s), then"
      echo "[dry-run]   services/$svc/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port $(port_of "$svc")"
      echo "[dry-run]   log .run/logs/$svc.log, pid file .run/pids/$svc.pid, wait up to ${HEALTH_LIMIT_S}s for /health"
    done
    [ "$want_seed" = 1 ] && echo "[dry-run] then the seed: $SEED_COMMAND"
    return 0
  fi

  mkdir -p "$LOGS" "$PIDS"
  chmod 700 "$RUN_DIR" "$LOGS" "$PIDS"

  start_docker
  for svc in "${SERVICES[@]}"; do
    start_service "$svc"
  done
  check_listen_addresses
  [ "$want_seed" = 1 ] && run_seed

  flights=$(count_flights)
  echo
  echo "Demo is running (all on 127.0.0.1)."
  echo "Demo page:  http://127.0.0.1:8000/demo"
  echo "Logs:       .run/logs/  (suppliers-sim.log, trips-service.log, agent-service.log)"
  echo "Stop:       scripts/dev.sh stop"
  if [ "$flights" = "0" ]; then
    echo
    echo "There are no flights to cancel yet. Add the demo data (add-only, safe to repeat) with:"
    echo "  scripts/dev.sh start --seed"
    echo "or:  $SEED_COMMAND"
  fi
}

# ---------- stop ----------

# Stops one service by its saved pid. Prints what it did. Returns 1 only if the port is still in use.
stop_service() {
  local svc=$1 file pid port waited=0 group
  file="$PIDS/$svc.pid"
  port=$(port_of "$svc")
  case "$(own_state "$svc")" in
    none)
      echo "$svc: not started by dev.sh (no pid file)"
      ;;
    stale)
      echo "$svc: was not running (it died or was stopped; see .run/logs/$svc.log)"
      rm -f "$file"
      ;;
    foreign)
      echo "$svc: the saved process id belongs to another process; it was NOT touched"
      rm -f "$file"
      ;;
    ours)
      pid=$(saved_pid "$svc")
      if [ "$DRY" = 1 ]; then
        echo "[dry-run] $svc: SIGTERM to the process group of pid $pid, wait up to ${STOP_LIMIT_S}s, then SIGKILL if needed"
        return 0
      fi
      group=$(ps -o pgid= -p "$pid" | tr -d ' ')
      # The whole process group, but only if the group is ours (setsid made the group id equal to the pid).
      if [ "$group" = "$pid" ]; then kill -TERM -- "-$pid" 2>/dev/null; else kill -TERM "$pid" 2>/dev/null; fi
      while alive "$pid" && [ "$waited" -lt $((STOP_LIMIT_S * 5)) ]; do
        sleep 0.2
        waited=$((waited + 1))
      done
      if alive "$pid"; then
        echo "$svc: did not stop within ${STOP_LIMIT_S}s, sending SIGKILL"
        if [ "$group" = "$pid" ]; then kill -KILL -- "-$pid" 2>/dev/null; else kill -KILL "$pid" 2>/dev/null; fi
        sleep 0.5
      fi
      rm -f "$file"
      echo "$svc: stopped"
      ;;
  esac
  if [ "$DRY" != 1 ] && port_listening "$port"; then
    echo "$svc: WARNING port $port is still in use by another process" >&2
    return 1
  fi
  return 0
}

cmd_stop() {
  local with_db=0 arg i svc status=0 started
  for arg in "$@"; do
    case "$arg" in
      --db) with_db=1 ;;
      --dry-run) DRY=1 ;;
      *) die "unknown option '$arg' (usage: scripts/dev.sh stop [--db] [--dry-run])" ;;
    esac
  done

  # Reverse of the start order.
  for ((i = ${#SERVICES[@]} - 1; i >= 0; i--)); do
    stop_service "${SERVICES[$i]}" || status=1
  done

  started=$(cat "$DOCKER_STARTED" 2>/dev/null || true)
  if [ "$DRY" = 1 ]; then
    grep -qx moto <<<"$started" && echo "[dry-run] docker compose stop moto (dev.sh started it)"
    [ "$with_db" = 1 ] && echo "[dry-run] docker compose stop postgres (--db)"
    return 0
  fi
  if grep -qx moto <<<"$started"; then
    (cd "$ROOT" && docker compose stop moto) >/dev/null 2>&1 && echo "docker: moto stopped"
    grep -vx moto "$DOCKER_STARTED" >"$DOCKER_STARTED.tmp" 2>/dev/null; mv -f "$DOCKER_STARTED.tmp" "$DOCKER_STARTED" 2>/dev/null
  else
    echo "docker: moto was not started by dev.sh, left as it is"
  fi
  if [ "$with_db" = 1 ]; then
    (cd "$ROOT" && docker compose stop postgres) >/dev/null 2>&1 && echo "docker: Postgres stopped (--db)"
    rm -f "$DOCKER_STARTED"
  else
    echo "docker: Postgres left running (use 'scripts/dev.sh stop --db' to stop it too)"
  fi
  return "$status"
}

# ---------- main ----------

case "${1:-}" in
  start)
    shift
    cmd_start "$@"
    ;;
  stop)
    shift
    cmd_stop "$@"
    ;;
  *)
    echo "usage: scripts/dev.sh start [--seed] [--dry-run]" >&2
    echo "       scripts/dev.sh stop [--db] [--dry-run]" >&2
    exit 2
    ;;
esac
