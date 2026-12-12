# ice-mint

Stateless HTTP service that mints short-lived TURN REST credentials for local development. It uses only Python's standard library.

## Quickstart

Requirements: Docker Compose, `curl`, and Python 3 for local tests.

```sh
make up
curl http://localhost:8080/healthz
curl -sS -X POST http://localhost:8080/credentials \
  -H 'Content-Type: application/json' \
  -d '{"user_id":"alice","ttl_seconds":600}'
```

`make up` builds the image, starts the container, and waits for `/healthz` to return 200. Defaults are local-only examples; configure `TURN_SHARED_SECRET`, `TURN_URIS`, and `PORT` for your environment. The Compose file enables `/crash` for chaos exercises. Do not expose that endpoint outside a local development environment.

## Verification and chaos test

```sh
make test   # unit tests plus HTTP and restart smoke checks
make chaos  # checks crash restart and docker kill recovery
make logs   # follow structured access logs
make down
```

The smoke check validates both HTTP endpoints, then exercises `POST /crash` and `docker kill -s KILL`. A process crash through `/crash` must be restarted automatically and return `/healthz` to 200 within ten seconds. An explicit `docker kill` is treated as a manual stop by Docker with `restart: unless-stopped`; that check starts the stopped container and verifies health recovery within ten seconds. The container is kept up for ten seconds before crash checks so the restart policy is active.

## Architecture and frty2 context

`app.py` serves requests with `ThreadingHTTPServer`. Credentials use the TURN REST convention: the username contains the Unix expiry timestamp and user ID, and the credential is base64-encoded HMAC-SHA1 over that username. No database or external service is involved. On `SIGTERM` or `SIGINT`, the service marks health as draining, stops accepting requests in a background shutdown thread, and waits up to five seconds for active requests.

The `frty2` context was not defined in the project brief; this section preserves the requested heading while describing the supplied TURN REST context.

## What to alert on

- Container healthcheck failures or repeated restarts.
- Sustained HTTP 5xx responses and elevated request latency.
- Unexpected `/crash` requests or a draining state that does not complete.
- Memory approaching the 64 MiB container limit.

## What I would change for production

- Supply the shared secret through a secret manager and rotate it safely.
- Restrict or remove the chaos endpoint from production builds and networks.
- Set explicit request and connection limits, and export metrics for latency, error rates, and restart counts.
- Reject colons in user IDs so the generated username keeps the expected single timestamp separator across strict TURN parsers.
- `ThreadingHTTPServer` starts a thread per connection, so a reconnect flood can exhaust memory or CPU. Use bounded concurrency, a reverse proxy, or an async server such as Uvicorn with FastAPI at larger scale.
- Use deployment readiness and termination grace periods that align with the five-second drain deadline.
- Validate user ID length and allowed characters against the consuming TURN server's requirements.

## How Codex was used

Codex generated the implementation, tests, container configuration, local orchestration, and this operator guide from the take-home requirements. The implementation can be reviewed and run locally with the commands above.
