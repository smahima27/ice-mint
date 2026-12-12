"""A small, stateless TURN REST credential minting service."""

import base64
import hashlib
import hmac
import json
import os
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
    return port, secret.encode("utf-8"), uris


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


def make_handler(state, *, secret, uris, chaos_enabled):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ice-mint"

        def log_message(self, _format, *_args):
            return

        def setup(self):
            state.enter_request()
            self._request_started = time.monotonic()
            self._access_status = 500
            super().setup()

        def finish(self):
            try:
                super().finish()
            finally:
                status = self._access_status
                if urlsplit(self.path).path != "/healthz" or status != 200:
                    print(json.dumps({
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "method": self.command,
                        "path": urlsplit(self.path).path,
                        "status": status,
                        "latency_ms": round((time.monotonic() - self._request_started) * 1000, 2),
                    }, separators=(",", ":")), flush=True)
                state.leave_request()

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
                if not isinstance(user_id, str) or not user_id:
                    raise ValueError("user_id must be a non-empty string")
                if ":" in user_id:
                    raise ValueError("user_id must not contain ':'")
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


def run():
    port, secret, uris = settings_from_env()
    state = ServiceState()
    chaos_enabled = os.environ.get("ENABLE_CHAOS_ENDPOINTS", "false").lower() == "true"
    server = Server(("0.0.0.0", port), make_handler(state, secret=secret, uris=uris,
                                                   chaos_enabled=chaos_enabled))

    def begin_shutdown(_signum, _frame):
        if state.draining.is_set():
            return
        state.draining.set()
        threading.Thread(target=server.shutdown, name="server-shutdown", daemon=True).start()

    signal.signal(signal.SIGTERM, begin_shutdown)
    signal.signal(signal.SIGINT, begin_shutdown)
    try:
        server.serve_forever(poll_interval=0.1)
    finally:
        state.draining.set()
        state.wait_for_requests(5)
        server.server_close()


if __name__ == "__main__":
    run()
