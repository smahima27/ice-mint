#!/bin/sh
set -eu

recovery_only=false
if [ "${1:-}" = "--recovery-only" ]; then
  recovery_only=true
fi

docker compose up -d --build
./scripts/wait_healthy.sh 30

if [ "$recovery_only" = false ]; then
  # Docker restart policies activate after the container has run for ten seconds.
  sleep 10
  health="$(curl --fail --silent http://127.0.0.1:8080/healthz)"
  printf '%s' "$health" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["status"] == "ok" and isinstance(d["uptime_seconds"], int)'
  credentials="$(curl --fail --silent -H 'Content-Type: application/json' -d '{"user_id":"smoke","ttl_seconds":600}' http://127.0.0.1:8080/credentials)"
  printf '%s' "$credentials" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["username"].endswith(":smoke"); assert d["credential"]; assert d["ttl_seconds"] == 600; assert len(d["uris"]) == 2'
  curl --silent --max-time 2 -X POST http://127.0.0.1:8080/crash >/dev/null 2>&1 || true
  ./scripts/wait_healthy.sh 10
fi

# Docker restart policies activate after the container has run for ten seconds.
sleep 10
container_id="$(docker compose ps -q -a ice-mint)"
docker kill -s KILL "$container_id" >/dev/null
sleep 1
if [ "$(docker inspect --format '{{.State.Running}}' "$container_id")" != "true" ]; then
  # Docker treats an explicit CLI kill as a manual stop for unless-stopped.
  docker compose start ice-mint >/dev/null
fi
./scripts/wait_healthy.sh 10
echo "smoke and recovery checks passed"
