#!/usr/bin/env bash
# Writes the .env files of the instance from environment variables.
#   write_env.sh <app dir>    check the values, then write
#   write_env.sh --check      check the values only
# Values are never printed (only their names) and never passed as arguments to a program:
# they are written with printf, which is part of bash itself.
set -euo pipefail
export LC_ALL=C   # the ranges below mean plain ASCII
umask 077         # every file made here is readable by its owner only, from the first moment

target=${1:?usage: write_env.sh <app dir> | --check}

KEY='^[A-Za-z0-9_-]{16,}$'   # openssl rand -hex 32 fits
bad=0

# check <name> <pattern> [optional]: the pattern also keeps out spaces, quotes, #, $ and new lines,
# which would change the meaning of a .env file.
check() {
  local name=$1 pattern=$2 value=${!1-}
  if [ -z "$value" ]; then
    [ "${3-}" = optional ] && return 0
    echo "write_env: $name is missing" >&2
    bad=1
  elif ! [[ $value =~ $pattern ]]; then
    echo "write_env: $name has a wrong form" >&2
    bad=1
  fi
}

check EC2_HOST '^[A-Za-z0-9.-]+$'
check POSTGRES_PASSWORD "$KEY"
check WEBHOOK_KEY "$KEY"
check INTERNAL_KEY "$KEY"
check DEMO_KEY "$KEY"
check SES_VERIFIED_TO '^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+$' optional
check LANGFUSE_PUBLIC_KEY '^[A-Za-z0-9._-]+$' optional
check LANGFUSE_SECRET_KEY '^[A-Za-z0-9._-]+$' optional
check LANGFUSE_HOST '^https://[A-Za-z0-9.-]+(:[0-9]+)?/?$' optional

set_count=0
for name in LANGFUSE_PUBLIC_KEY LANGFUSE_SECRET_KEY LANGFUSE_HOST; do
  if [ -n "${!name-}" ]; then set_count=$((set_count + 1)); fi
done
if [ "$set_count" != 0 ] && [ "$set_count" != 3 ]; then
  echo "write_env: set all three LANGFUSE_ values, or none of them" >&2
  bad=1
fi

[ "$bad" = 0 ] || exit 1
[ "$target" != --check ] || exit 0

tmp=""
trap 'rm -f "$tmp"' EXIT

# write_file <path> <line>...: a new file (mktemp makes it mode 600) that then takes the place of the old
# one, so an older file with wider permissions never receives the new values.
write_file() {
  local path=$1
  shift
  mkdir -p "$(dirname "$path")"
  tmp=$(mktemp "$path.XXXXXX")
  printf '%s\n' "$@" >"$tmp"
  mv -f "$tmp" "$path"
}

database_url="postgresql://issta:${POSTGRES_PASSWORD}@127.0.0.1:5432/issta"

# Email is on exactly when there is an address to send to. To turn it off, remove the secret and deploy again.
email_mode=store
if [ -n "${SES_VERIFIED_TO-}" ]; then email_mode=ses; fi

# Read by docker compose (deploy/compose.yaml).
write_file "$target/.env" "POSTGRES_PASSWORD=$POSTGRES_PASSWORD"

write_file "$target/services/trips-service/.env" \
  "APP_ENV=aws" \
  "DATABASE_URL=$database_url" \
  "SUPPLIERS_URL=http://127.0.0.1:8001" \
  "SES_VERIFIED_TO=${SES_VERIFIED_TO-}" \
  "EMAIL_MODE=$email_mode" \
  "SQS_ENDPOINT_URL=" \
  "JOBS_QUEUE_NAME=asaf-issta-jobs" \
  "AWS_REGION=us-east-1" \
  "WEBHOOK_KEY=$WEBHOOK_KEY" \
  "INTERNAL_KEY=$INTERNAL_KEY" \
  "PUBLIC_BASE_URL=http://$EC2_HOST:8000" \
  "AGENT_URL=http://127.0.0.1:8002" \
  "DEMO_KEY=$DEMO_KEY"

write_file "$target/services/suppliers-sim/.env" \
  "APP_ENV=aws" \
  "DATABASE_URL=$database_url" \
  "TRIPS_WEBHOOK_URL=http://127.0.0.1:8000/webhooks/airline" \
  "WEBHOOK_KEY=$WEBHOOK_KEY"

# RAGFlow is left out until PR 16: every case then gets the fixed template.
write_file "$target/services/agent-service/.env" \
  "APP_ENV=aws" \
  "SQS_ENDPOINT_URL=" \
  "JOBS_QUEUE_NAME=asaf-issta-jobs" \
  "AWS_REGION=us-east-1" \
  "SUPPLIERS_URL=http://127.0.0.1:8001" \
  "TRIPS_URL=http://127.0.0.1:8000" \
  "INTERNAL_KEY=$INTERNAL_KEY" \
  "LLM_MODE=bedrock" \
  "LANGFUSE_PUBLIC_KEY=${LANGFUSE_PUBLIC_KEY-}" \
  "LANGFUSE_SECRET_KEY=${LANGFUSE_SECRET_KEY-}" \
  "LANGFUSE_HOST=${LANGFUSE_HOST-}"
