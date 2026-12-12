# ice-mint

Stateless HTTP service that mints short-lived TURN REST credentials for local development. Python’s standard library provides the HTTP server, HMAC implementation and test runner, keeping the local setup free of third-party packages.

## Quickstart

Requirements: Docker Compose, `curl`, and Python 3 for local tests.

```sh
make up
curl http://localhost:8080/healthz
curl -sS -X POST http://localhost:8080/credentials \
  -H 'Content-Type: application/json' \
  -d '{"user_id":"alice","ttl_seconds":600}'
```

`make up` builds the image, starts the container, and waits for `/healthz` to return 200.

## Local configuration

Set these variables in your shell or a local `.env` file before running Compose. Use the configured port in the curl examples.

| Variable | Default |
| --- | --- |
| `PORT` | `8080` on both host and container |
| `TURN_SHARED_SECRET` | `local-dev-secret-change-in-prod` |
| `TURN_URIS` | `stun:stun.example.local:3478,turn:turn.example.local:3478?transport=udp` |
| `MAX_CONCURRENT_REQUESTS` | `64` |

Compose binds to `127.0.0.1` and enables `POST /crash` for local testing. Running Python directly leaves the route disabled unless you set `ENABLE_CHAOS_ENDPOINTS=true`.

## Verification and chaos test

```sh
make test   # unit tests plus HTTP and restart smoke checks
make chaos  # verifies automatic recovery after POST /crash
make logs   # follow structured access logs
make down
```

The smoke check validates both endpoints, records the container's Docker `RestartCount` and start time, then calls `POST /crash`. It accepts only an HTTP 2xx response or the expected dropped connection, then requires a higher restart count, a new start time and HTTP 200 from `/healthz` within ten seconds of issuing the crash request. It checks credential minting again after recovery. The ten-second warm-up before the crash is separate from the recovery deadline.

## Architecture and frty2 context

In a live video and messaging platform like **frty2**, clients behind restrictive firewalls rely on TURN relay servers to establish calls. `ice-mint` models the stateless credential-minting tier for that flow: it generates short-lived, base64-encoded HMAC-SHA1 credentials (`<unix_expiry>:<user_id>`) using a shared secret so TURN servers can validate callers with zero database lookups.

- **Concurrency & safety:** `app.py` runs on Python's `ThreadingHTTPServer` with a `BoundedSemaphore` (`MAX_CONCURRENT_REQUESTS`, default `64`) that sheds excess load with `503` before spawning threads, a 5-second socket timeout, and strict `user_id` validation (`[A-Za-z0-9._@-]{1,64}`).
- **Graceful shutdown:** On `SIGTERM` or `SIGINT`, `/healthz` immediately returns `503 {"status":"draining"}` while a background thread gives in-flight requests up to 5 seconds to complete.

## What to alert on

- **Elevated 5xx or `503 server busy` rates:** Requests rejected before parsing log status 503 with null method and path. A spike can indicate a client reconnect storm (e.g., thousands of frty2 users reconnecting simultaneously) before call setup fails broadly.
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

I chose Python and asked for unbuffered logs, shutdown on a background thread to avoid deadlock, and a gated crash endpoint. Codex drafted the implementation, tests and container configuration. During review, Codex identified a false positive in the crash test and added checks for a real Docker restart and timely HTTP recovery. Codex ran the unit and Docker integration tests locally.
