#!/bin/sh
set -eu
limit="${1:-30}"
container_id="$(docker compose ps -q ice-mint)"
port="$(docker inspect --format '{{range .NetworkSettings.Ports}}{{range .}}{{.HostPort}}{{end}}{{end}}' "$container_id")"
base="http://127.0.0.1:$port"
elapsed=0
while [ "$elapsed" -lt "$limit" ]; do
  if [ "$(curl -s --max-time 1 -o /dev/null -w '%{http_code}' "$base/healthz")" = 200 ]; then
    echo "ice-mint is healthy at $base" >&2
    echo "$base"
    exit 0
  fi
  sleep 1
  elapsed=$((elapsed + 1))
done
echo "ice-mint did not become healthy" >&2
docker compose ps >&2
exit 1
