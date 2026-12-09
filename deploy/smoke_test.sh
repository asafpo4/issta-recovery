#!/usr/bin/env bash
# The smoke test of a deploy (steps 18.6 and 18.7). Runs ON the instance, against 127.0.0.1 only. Usage: smoke_test.sh
#
# WHAT IT PROVES: the chain webhook -> trips-service -> queue -> agent-service -> trips-service -> notification
# works after a deploy. It does NOT prove the allocation or the law explanation: the evals do that.
# The smoke flight is about 300 days ahead, so its year (2027) has no legal amounts, the agent gives the case no
# offers, and the case ends as CONTACT. That is a good end state here: the chain worked. Do not add 2027 to
# amounts.csv for this.
#
# 0. Wait up to 30 seconds for trips-service to answer its health check (the services were just restarted).
# 1. Remove the smoke data of an earlier crash, if any.
# 2. Create one SMK flight with one booking (trips-service/app/smoke.py).
# 3. Send the cancellation (CNL) to the webhook of trips-service, as suppliers-sim does. It must answer 202.
# 4. Wait up to 90 seconds until the case is OFFERED or CONTACT and its email has the status SKIPPED.
# 5. Remove the smoke data again. This also happens on a failure, on Ctrl+C and on a stop signal (the trap).
#
# Exit 0 only when every check passed. Every failure is one line "smoke: FAIL ...": no key, no address.
# The agent-service sees the SMK flight number and uses no model, no seat search and no law search. The
# traveler address of the smoke data is never the verified one, so no email is sent.
set -euo pipefail

APP=${ISSTA_DIR:-/home/ubuntu/issta}   # ISSTA_* and SMOKE_* are changed by the tests only
TRIPS_DIR=$APP/services/trips-service
PYTHON=${SMOKE_PYTHON:-$TRIPS_DIR/.venv/bin/python}
URL=http://127.0.0.1:8000/webhooks/airline
LIMIT=${SMOKE_LIMIT:-90}
INTERVAL=${SMOKE_INTERVAL:-2}
HEALTH_LIMIT=${SMOKE_HEALTH_LIMIT:-30}
HEALTH_URL=http://127.0.0.1:8000/health

fail() {
  echo "smoke: FAIL $*"
  exit 1
}

# app.smoke runs in the folder of trips-service, where its .env is. Its error text is hidden: it can hold
# the address of the database. The caller prints its own line.
smoke() {
  (cd "$TRIPS_DIR" && "$PYTHON" -m app.smoke "$@" 2>/dev/null)
}

# The key is read, never sourced and never printed. It goes to curl on stdin, not as an argument, because
# the arguments of a process can be seen by every user of the machine.
[ -r "$TRIPS_DIR/.env" ] || fail "the .env file of trips-service was not found"
key=$(grep -m1 '^WEBHOOK_KEY=' "$TRIPS_DIR/.env" | cut -d= -f2-) || true
[ -n "$key" ] || fail "WEBHOOK_KEY is not set in the .env file of trips-service"

# The services were just restarted by the deploy. wait_for_health.sh prints its own line; it is hidden here,
# and one clear line of this script takes its place.
bash "$(dirname "${BASH_SOURCE[0]}")/wait_for_health.sh" "$HEALTH_URL" "$HEALTH_LIMIT" 2> /dev/null ||
  fail "trips-service did not answer its health check within $HEALTH_LIMIT seconds"
echo "smoke: trips-service is answering"

# From here on something can be left in the database, so the cleanup runs on every way out.
# It keeps the exit status, and turns a success into a failure when the cleanup itself did not work.
on_exit() {
  local code=$?
  trap - EXIT INT TERM
  if ! smoke cleanup > /dev/null; then
    echo "smoke: FAIL cleanup did not work, smoke data may be left in the database"
    if [ "$code" -eq 0 ]; then code=1; fi
  fi
  exit "$code"
}
trap on_exit EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

earlier=$(smoke cleanup) || fail "could not remove the smoke data of an earlier run"
if [ "$earlier" != "removed 0" ]; then
  echo "smoke: an earlier run left smoke data: cleaned"
fi

flight=$(smoke create) || fail "create of the smoke data did not work"
read -r number direction scheduled_time <<< "$flight"
[ -n "${scheduled_time:-}" ] || fail "create of the smoke data gave an answer that is not understood"

notice_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
body=$(printf '{"type":"CNL","flight_number":"%s","direction":"%s","scheduled_time":"%s","notice_at":"%s"}' \
  "$number" "$direction" "$scheduled_time" "$notice_at")
code=$(printf 'X-Webhook-Key: %s\n' "$key" |
  curl -sS --max-time 15 -o /dev/null -w '%{http_code}' -H @- -H 'Content-Type: application/json' \
    -d "$body" "$URL" 2> /dev/null) || fail "the webhook of trips-service could not be reached"
[ "$code" = 202 ] || fail "the webhook answered $code, expected 202"
echo "smoke: webhook answered 202"

end=$((SECONDS + LIMIT))  # SECONDS: how long this shell has been running
while true; do
  line=$(smoke status) || fail "the status of the smoke case could not be read"
  case_status=${line#case=}
  case_status=${case_status%% *}
  email_status=${line##*email=}
  # A status other than SKIPPED means a real send was tried: stop at once, do not wait.
  if [ "$email_status" != none ] && [ "$email_status" != SKIPPED ]; then
    fail "the email was $email_status, expected SKIPPED"
  fi
  ended=false
  if [ "$case_status" = OFFERED ] || [ "$case_status" = CONTACT ]; then ended=true; fi
  if [ "$ended" = true ] && [ "$email_status" = SKIPPED ]; then
    echo "smoke: OK case $case_status, email SKIPPED"
    exit 0
  fi
  # -gt, not -ge: SECONDS counts whole seconds, so "equal" can come up to a second early.
  if [ "$SECONDS" -gt "$end" ]; then
    if [ "$ended" = true ]; then
      fail "the case is $case_status but its email has no status after $LIMIT seconds"
    fi
    fail "the case has no end state after $LIMIT seconds"
  fi
  sleep "$INTERVAL"
done
