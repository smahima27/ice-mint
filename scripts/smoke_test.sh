#!/bin/sh
set -eu
docker compose up -d --build
base="$(./scripts/wait_healthy.sh 30)"

check_credentials() {
  credentials="$(curl -fsS --max-time 5 -H 'Content-Type: application/json' \
    -d '{"user_id":"smoke","ttl_seconds":600}' "$base/credentials")"
  printf '%s' "$credentials" | python3 -c '
import json, sys
d = json.load(sys.stdin)
assert d["username"].endswith(":smoke") and d["credential"]
assert d["ttl_seconds"] == 600
assert isinstance(d["uris"], list) and d["uris"]
'
}

if [ "${1:-}" != "--recovery-only" ]; then
  health="$(curl -fsS --max-time 5 "$base/healthz")"
  printf '%s' "$health" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["status"] == "ok" and isinstance(d["uptime_seconds"], int)'
  check_credentials
fi

# Allow the container to stabilize before exercising the restart policy.
sleep 10
python3 scripts/check_recovery.py "$(docker compose ps -q ice-mint)" "$base"
check_credentials
echo "smoke and recovery checks passed"
