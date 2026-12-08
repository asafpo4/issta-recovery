#!/usr/bin/env bash
# Sets up and starts the whole system on the instance. Run as the user ubuntu, after the repo was cloned to
# /home/ubuntu/issta. Safe on a brand new instance and safe to run again.
#
# The secrets come in as environment variables (see write_env.sh for the names), never as arguments.
# The Actions log is public, so this script prints only its own lines. Everything the tools print goes to a
# log file on the instance, because their errors can hold the account ID or an address.
set -euo pipefail

APP=${ISSTA_DIR:-/home/ubuntu/issta}            # ISSTA_* are changed by the tests only
LOG=${ISSTA_LOG:-/home/ubuntu/issta-deploy.log}
APT_PAUSE=${ISSTA_APT_PAUSE:-10}
UV_VERSION=0.13.6
UV="$HOME/.local/bin/uv"
SERVICES=(suppliers-sim trips-service agent-service)
UNITS=(asaf-issta-suppliers.service asaf-issta-trips.service asaf-issta-agent.service)
SECRETS=(EC2_HOST POSTGRES_PASSWORD WEBHOOK_KEY INTERNAL_KEY DEMO_KEY SES_VERIFIED_TO
  LANGFUSE_PUBLIC_KEY LANGFUSE_SECRET_KEY LANGFUSE_HOST
  RAGFLOW_URL RAGFLOW_API_KEY RAGFLOW_DATASET_ID)

# Keep the secrets as variables of this script only: the installers and tools below do not inherit them.
# shellcheck disable=SC2163
export -n "${SECRETS[@]}"

with_secrets() {
  # shellcheck disable=SC2163
  (export "${SECRETS[@]}" && "$@")
}

# Before anything is touched: are all the values there?
with_secrets bash "$APP/deploy/write_env.sh" --check

(umask 077 && : >>"$LOG")
chmod 600 "$LOG"
exec 3>&1                        # 3 = what the caller sees
exec </dev/null >>"$LOG" 2>&1    # no program can wait for an answer; their output stays here

STEP=start
# Runs when the script ends. "local status=$?" takes the exit code at once, before anything else runs.
on_exit() {
  local status=$?
  if [ "$status" != 0 ]; then
    echo "deploy: FAILED at step: $STEP (details in $LOG on the instance)" >&3
  fi
}
trap on_exit EXIT

say() {
  STEP=$1
  echo "deploy: $1" >&3
  echo "== $1"
}

apt() {
  sudo -n env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a \
    apt-get -o DPkg::Lock::Timeout=600 -o Dpkg::Options::=--force-confold "$@"
}

say "wait for cloud-init"
# On a new instance the first boot is still installing things. A "degraded" result is not a reason to stop.
if command -v cloud-init >/dev/null; then timeout 900 cloud-init status --wait || true; fi

say "install packages"
missing=()
command -v docker >/dev/null || missing+=(docker.io)
docker compose version >/dev/null 2>&1 || missing+=(docker-compose-v2)
command -v unzip >/dev/null || missing+=(unzip)
command -v curl >/dev/null || missing+=(curl)
if [ "${#missing[@]}" != 0 ]; then
  # "apt-get update" does not wait for the lock by itself, so it is tried again.
  for try in $(seq 30); do
    apt update && break
    [ "$try" != 30 ] || exit 1
    sleep "$APT_PAUSE"
  done
  apt install -y "${missing[@]}"
fi

say "install the AWS CLI and uv"
if ! command -v aws >/dev/null; then
  work=$(mktemp -d)
  curl -fsSL https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip -o "$work/awscliv2.zip"
  unzip -q "$work/awscliv2.zip" -d "$work"
  sudo -n "$work/aws/install"
  rm -rf "$work"
fi
if [[ "$("$UV" --version 2>/dev/null || true)" != "uv $UV_VERSION"* ]]; then
  curl -LsSf "https://astral.sh/uv/$UV_VERSION/install.sh" | env INSTALLER_NO_MODIFY_PATH=1 sh
fi

say "queues"
# They are made by hand (infra/README.md). Nothing of the answer is kept: it holds the account ID.
for queue in asaf-issta-jobs asaf-issta-jobs-dlq; do
  if ! aws sqs get-queue-url --region us-east-1 --queue-name "$queue" >/dev/null 2>&1; then
    echo "deploy: the queue $queue cannot be found with the instance role" >&3
    exit 1
  fi
done

say "settings files"
with_secrets bash "$APP/deploy/write_env.sh" "$APP"
unset "${SECRETS[@]}"

say "Postgres"
sudo -n systemctl enable --now docker
sudo -n docker compose -f "$APP/deploy/compose.yaml" --env-file "$APP/.env" up -d --wait --wait-timeout 180

for service in "${SERVICES[@]}"; do
  say "dependencies of $service"
  (cd "$APP/services/$service" && "$UV" sync --locked --no-dev)
done

say "systemd units"
sudo -n install -m 644 "$APP"/deploy/*.service /etc/systemd/system/
sudo -n systemctl daemon-reload
sudo -n systemctl enable "${UNITS[@]}" asaf-issta-seed.service
for unit in "${UNITS[@]}"; do
  sudo -n systemctl restart "$unit"
done

say "health checks"
for port in 8001 8000 8002; do
  bash "$APP/deploy/wait_for_health.sh" "http://127.0.0.1:$port/health" 120
done
# agent-service answers 200 also while it cannot read the queue: it is ready only when the consumer runs.
for try in $(seq 60); do
  [[ "$(curl -fsS --max-time 2 http://127.0.0.1:8002/health || true)" != *'"consumer":"running"'* ]] || break
  if [ "$try" = 60 ]; then
    echo "deploy: agent-service does not read the queue" >&3
    exit 1
  fi
  sleep 1
done

say "seed"
sudo -n systemctl start asaf-issta-seed.service

say "flight watcher"
# The Lambda gets the handler.py of this commit. The function is made by hand (infra/README.md, block 18).
zip="$HOME/issta-watcher.zip"    # kept, so the command below can be run again by hand
python3 -I -m zipfile -c "$zip" "$APP/lambdas/flight-watcher/handler.py"
update=(aws lambda update-function-code --region us-east-1 --function-name asaf-issta-flight-watcher
  --zip-file "fileb://$zip")
# BOTH streams are thrown away, not even logged: the answer holds the variables (WEBHOOK_KEY) and an error
# holds the function's ARN, with the account ID. --query keeps the variables out when it is run by hand.
if ! "${update[@]}" >/dev/null 2>&1; then
  echo "deploy: the flight watcher was not updated, and the reason is in no log. To see it, run on the instance: ${update[*]} --query LastModified --output text" >&3
  exit 1
fi

say "done"
