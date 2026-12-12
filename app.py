"""A small, stateless TURN REST credential minting service."""

import base64
import hashlib
import hmac
import json
import os
import re
import signal
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

DEFAULT_TTL = 600
MIN_TTL = 60
MAX_TTL = 86_400
DEFAULT_SECRET = "local-dev-secret-change-in-prod"
DEFAULT_URIS = "stun:stun.example.local:3478,turn:turn.example.local:3478?transport=udp"
DEFAULT_MAX_CONCURRENT_REQUESTS = 64
REQUEST_TIMEOUT_SECONDS = 5.0
USER_ID_PATTERN = re.compile(r"[A-Za-z0-9._@-]{1,64}\Z")


def settings_from_env():
    try:
        port = int(os.environ.get("PORT", "8080"))
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError as exc:
        raise ValueError("PORT must be an integer from 1 to 65535") from exc
    secret = os.environ.get("TURN_SHARED_SECRET", DEFAULT_SECRET)
    if not secret:
        raise ValueError("TURN_SHARED_SECRET must not be empty")
    uris = [value.strip() for value in os.environ.get("TURN_URIS", DEFAULT_URIS).split(",") if value.strip()]
    try:
        max_concurrent_requests = int(os.environ.get(
            "MAX_CONCURRENT_REQUESTS", str(DEFAULT_MAX_CONCURRENT_REQUESTS)
        ))
        if max_concurrent_requests < 1:
            raise ValueError
    except ValueError as exc:
        raise ValueError("MAX_CONCURRENT_REQUESTS must be a positive integer") from exc
    return port, secret.encode("utf-8"), uris, max_concurrent_requests


def mint_credentials(user_id="anonymous", ttl_seconds=DEFAULT_TTL, *, secret, uris, now=None):
    ttl_seconds = max(MIN_TTL, min(MAX_TTL, ttl_seconds))
    expiry = int(time.time() if now is None else now) + ttl_seconds
    username = f"{expiry}:{user_id}"
    digest = hmac.new(secret, username.encode("utf-8"), hashlib.sha1).digest()
    return {"username": username, "credential": base64.b64encode(digest).decode("ascii"),
            "ttl_seconds": ttl_seconds, "uris": list(uris)}


class ServiceState:
    def __init__(self):
        self.started_at = time.monotonic()
        self.draining = threading.Event()
        self.active_condition = threading.Condition()
        self.active_requests = 0

    def enter_request(self):
        with self.active_condition:
            self.active_requests += 1

    def leave_request(self):
        with self.active_condition:
            self.active_requests -= 1
            self.active_condition.notify_all()

    def wait_for_requests(self, timeout):
        deadline = time.monotonic() + timeout
        with self.active_condition:
            while self.active_requests:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                self.active_condition.wait(remaining)


def log_access(method, path, status, started):
    if path == "/healthz" and status == 200:
        return
    print(json.dumps({
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "method": method,
        "path": path,
        "status": status,
        "latency_ms": round((time.monotonic() - started) * 1000, 2),
    }, separators=(",", ":")), flush=True)


def make_handler(state, *, secret, uris, chaos_enabled):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ice-mint"

        def log_message(self, _format, *_args):
            return

        def setup(self):
            self._request_started = time.monotonic()
            self._access_status = 500
            super().setup()

        def finish(self):
            try:
                super().finish()
            finally:
                if hasattr(self, "path"):
                    log_access(self.command, self.path.partition("?")[0],
                               self._access_status, self._request_started)

        def send_error(self, code, message=None, explain=None):
            self._access_status = code
            super().send_error(code, message, explain)

        def send_json(self, status, payload):
            body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            self._access_status = status
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = True

        def do_GET(self):
            if urlsplit(self.path).path != "/healthz":
                self.send_json(404, {"error": "not found"})
            elif state.draining.is_set():
                self.send_json(503, {"status": "draining"})
            else:
                self.send_json(200, {"status": "ok", "uptime_seconds": int(time.monotonic() - state.started_at)})

        def do_POST(self):
            path = urlsplit(self.path).path
            if state.draining.is_set():
                self.send_json(503, {"status": "draining"})
                return
            if path == "/crash":
                if not chaos_enabled:
                    self.send_json(404, {"error": "not found"})
                else:
                    os._exit(1)
                return
            if path != "/credentials":
                self.send_json(404, {"error": "not found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 0 or length > 16_384:
                    raise ValueError("request body too large")
                raw = self.rfile.read(length) if length else b"{}"
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise ValueError("JSON body must be an object")
                user_id = data.get("user_id", "anonymous")
                if not isinstance(user_id, str) or not USER_ID_PATTERN.fullmatch(user_id):
                    raise ValueError(
                        "user_id must be 1-64 characters using only letters, digits, '.', '_', '@', or '-'"
                    )
                ttl = data.get("ttl_seconds", DEFAULT_TTL)
                if isinstance(ttl, bool) or not isinstance(ttl, int):
                    raise ValueError("ttl_seconds must be an integer")
            except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                self.send_json(400, {"error": str(exc) or "invalid JSON"})
                return
            self.send_json(200, mint_credentials(user_id, ttl, secret=secret, uris=uris))

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_timeout = REQUEST_TIMEOUT_SECONDS

    def __init__(self, server_address, handler_class, *, state, max_concurrent_requests):
        super().__init__(server_address, handler_class)
        self.state = state
        self.request_slots = threading.BoundedSemaphore(max_concurrent_requests)
        self.timeout = REQUEST_TIMEOUT_SECONDS

    def process_request(self, request, client_address):
        request.settimeout(REQUEST_TIMEOUT_SECONDS)
        if not self.request_slots.acquire(blocking=False):
            started = time.monotonic()
            body = b'{"error":"server busy"}'
            response = (
                b"HTTP/1.1 503 Service Unavailable\r\n"
                b"Content-Type: application/json; charset=utf-8\r\n"
                b"Connection: close\r\n"
                + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
                + body
            )
            try:
                request.sendall(response)
            except OSError:
                pass
            finally:
                # Rejected before parsing the request line.
                log_access(None, None, 503, started)
                self.shutdown_request(request)
            return

        self.state.enter_request()
        try:
            super().process_request(request, client_address)
        except Exception:
            self.state.leave_request()
            self.request_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.state.leave_request()
            self.request_slots.release()


def begin_shutdown(server, state):
    if state.draining.is_set():
        return
    state.draining.set()

    def drain_and_stop():
        state.wait_for_requests(5)
        server.shutdown()

    threading.Thread(target=drain_and_stop, name="server-shutdown", daemon=True).start()


def run():
    port, secret, uris, max_concurrent_requests = settings_from_env()
    state = ServiceState()
    chaos_enabled = os.environ.get("ENABLE_CHAOS_ENDPOINTS", "false").lower() == "true"
    server = Server(
        ("0.0.0.0", port),
        make_handler(state, secret=secret, uris=uris, chaos_enabled=chaos_enabled),
        state=state,
        max_concurrent_requests=max_concurrent_requests,
    )

    def handle_signal(_signum, _frame):
        begin_shutdown(server, state)

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)
    try:
        server.serve_forever(poll_interval=0.1)
    finally:
        state.draining.set()
        server.server_close()


if __name__ == "__main__":
    run()
