#!/bin/sh
set -eu
limit="${1:-30}"
elapsed=0
while [ "$elapsed" -lt "$limit" ]; do
  if curl --fail --silent http://127.0.0.1:8080/healthz >/dev/null; then
    echo "ice-mint is healthy"
    exit 0
  fi
  sleep 1
  elapsed=$((elapsed + 1))
done
echo "ice-mint did not become healthy within ${limit}s" >&2
docker compose ps >&2
exit 1
