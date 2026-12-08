#!/usr/bin/env bash
# Usage: wait_for_health.sh <url> <limit in seconds>
# Returns 0 as soon as the URL answers with success, 1 with one clear line when the limit has passed.
set -u

url=$1
limit=$2
end=$((SECONDS + limit))  # SECONDS: how long this shell has been running

until curl -fsS --max-time 2 -o /dev/null "$url" 2>/dev/null; do
  # -gt, not -ge: SECONDS counts whole seconds, so "equal" can come up to a second early.
  if [ "$SECONDS" -gt "$end" ]; then
    echo "wait_for_health: no answer from $url after $limit seconds" >&2
    exit 1
  fi
  sleep 1
done
