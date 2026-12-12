#!/bin/sh
set -eu

recovery_only=false
if [ "${1:-}" = "--recovery-only" ]; then
  recovery_only=true
fi

docker compose up -d --build
./scripts/wait_healthy.sh 30

if [ "$recovery_only" = false ]; then
  health="$(curl --fail --silent http://127.0.0.1:8080/healthz)"
  printf '%s' "$health" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["status"] == "ok" and isinstance(d["uptime_seconds"], int)'
  credentials="$(curl --fail --silent -H 'Content-Type: application/json' -d '{"user_id":"smoke","ttl_seconds":600}' http://127.0.0.1:8080/credentials)"
  printf '%s' "$credentials" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["username"].endswith(":smoke"); assert d["credential"]; assert d["ttl_seconds"] == 600; assert len(d["uris"]) == 2'
fi

# Docker only applies restart policies after the container has run for ten seconds.
sleep 10
container_id="$(docker compose ps -q ice-mint)"
restart_before="$(docker inspect --format '{{.RestartCount}}' "$container_id")"
started_before="$(docker inspect --format '{{.State.StartedAt}}' "$container_id")"

# os._exit(1) drops the connection mid-response; an HTTP 2xx is also accepted.
if crash_status="$(curl --silent --max-time 3 --output /dev/null --write-out '%{http_code}' \
  -X POST http://127.0.0.1:8080/crash)"; then
  case "$crash_status" in
    2??) ;;
    *) echo "POST /crash returned HTTP $crash_status" >&2; exit 1 ;;
  esac
else
  curl_status=$?
  case "$curl_status" in
    52|56) ;;
    *) echo "POST /crash failed unexpectedly (curl exit $curl_status)" >&2; exit 1 ;;
  esac
fi

elapsed=0
restarted=false
while [ "$elapsed" -lt 10 ]; do
  running="$(docker inspect --format '{{.State.Running}}' "$container_id")"
  restart_count="$(docker inspect --format '{{.RestartCount}}' "$container_id")"
  started_at="$(docker inspect --format '{{.State.StartedAt}}' "$container_id")"
  if [ "$running" = "true" ] && {
    [ "$restart_count" -gt "$restart_before" ] || [ "$started_at" != "$started_before" ];
  }; then
    restarted=true
    break
  fi
  sleep 1
  elapsed=$((elapsed + 1))
done
if [ "$restarted" != "true" ]; then
  echo "Docker did not restart ice-mint within 10s (RestartCount=$restart_count)" >&2
  docker compose ps >&2
  exit 1
fi

./scripts/wait_healthy.sh 10
credentials="$(curl --fail --silent -H 'Content-Type: application/json' \
  -d '{"user_id":"smoke","ttl_seconds":600}' http://127.0.0.1:8080/credentials)"
printf '%s' "$credentials" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["username"].endswith(":smoke"); assert d["credential"]; assert d["ttl_seconds"] == 600; assert len(d["uris"]) == 2'
echo "smoke and recovery checks passed"
