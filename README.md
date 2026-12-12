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
make chaos  # verifies automatic recovery after POST /crash
make logs   # follow structured access logs
make down
```

The smoke check validates both endpoints, records the container's Docker `RestartCount` and start time, then calls `POST /crash`. It accepts only an HTTP 2xx response or the expected dropped connection, requires Docker to restart the container within ten seconds, and checks health and credential minting afterward. The service must run for ten seconds before the restart policy activates.

## Architecture and frty2 context

In a live video and messaging platform like **frty2**, clients behind restrictive firewalls rely on TURN relay servers to establish calls. `ice-mint` models the stateless credential-minting tier for that flow: it generates short-lived, base64-encoded HMAC-SHA1 credentials (`<unix_expiry>:<user_id>`) using a shared secret so TURN servers can validate callers with zero database lookups.

- **Concurrency & safety:** `app.py` runs on Python's `ThreadingHTTPServer` with a `BoundedSemaphore` (`MAX_CONCURRENT_REQUESTS`, default `64`) that sheds excess load with `503` before spawning threads, a 5-second socket timeout, and strict `user_id` validation (`[A-Za-z0-9._@-]{1,64}`).
- **Graceful shutdown:** On `SIGTERM` or `SIGINT`, `/healthz` immediately returns `503 {"status":"draining"}` while a background thread gives in-flight requests up to 5 seconds to complete.

## What to alert on

- **Elevated 5xx or `503 server busy` rates:** Signals a client reconnect storm (e.g., thousands of frty2 users reconnecting simultaneously) before call setup fails broadly.
- **Container healthcheck failures or repeated restarts:** Indicates crash loops or OOM kills approaching the 64 MiB limit.
- **Elevated `/credentials` p99 latency:** Slows down call join times directly.
- **Unexpected `/crash` requests or stuck draining states.**

## What I would change for production

- **Secret management & rotation:** Inject `TURN_SHARED_SECRET` from a secret manager and support dual-key rotation so credentials don't break mid-rollout.
- **Remove chaos routes:** Strip `/crash` from production builds entirely rather than relying on an env-var flag.
- **Runtime & edge protection:** Put `ice-mint` behind an L7 proxy/load balancer with per-client rate limiting, and swap `ThreadingHTTPServer` for an async server (or Go) at high reconnect volume.
- **Observability:** Export Prometheus/OpenTelemetry metrics (latency histograms, `503` load-shed counts, restart counters) alongside structured JSON logs.
- **Orchestration:** Run multiple replicas with Kubernetes readiness/liveness probes and a `terminationGracePeriodSeconds` aligned with the 5-second drain window.

## Bugs Caught During Verification

- The initial crash smoke test swallowed `curl` errors with `|| true` and could pass on a `404`. It now asserts an expected dropped connection (`52`/`56`) or `2xx` and verifies Docker's `RestartCount`/`StartedAt` actually incremented.
- `docker kill` behaved like a manual stop under local `unless-stopped` rules; `make chaos` now triggers an in-process exit via `POST /crash` to exercise automatic restarts.
- Initial shutdown stopped accepting connections immediately, hiding the `503 draining` health response while in-flight work finished; it now keeps answering `/healthz` during the drain window.

## How Codex was used

Codex drafted the initial plan, service, tests, and container files. I pushed back on its plan to enforce unbuffered container logs (`PYTHONUNBUFFERED=1`), avoid a `SIGTERM` shutdown deadlock in `ThreadingHTTPServer`, bound request concurrency, harden `user_id` validation, and fix the false-positive crash-recovery test before finalizing.
