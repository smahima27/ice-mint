import socket
from unittest.mock import patch
import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app import (
    DEFAULT_TTL,
    Server,
    ServiceState,
    begin_shutdown,
    make_handler,
    mint_credentials,
)


def request_json(base, path, method="GET", body=None):
    data = None if body is None else json.dumps(body).encode()
    req = Request(base + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urlopen(req, timeout=2) as response:
            return response.status, json.loads(response.read())
    except HTTPError as exc:
        with exc:
            return exc.code, json.loads(exc.read())


def controlled_handler(state, started, release):
    handler = make_handler(
        state, secret=b"test-secret", uris=["stun:test.local:3478"], chaos_enabled=False
    )

    class ControlledHandler(handler):
        def do_GET(self):
            if self.path == "/slow":
                started.set()
                release.wait()
                self.send_json(200, {"status": "finished"})
                return
            super().do_GET()

    return ControlledHandler


class HandlerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.secret = b"test-secret"
        cls.uris = ["stun:test.local:3478", "turn:test.local:3478?transport=udp"]
        cls.state = ServiceState()
        cls.server = Server(("127.0.0.1", 0), make_handler(
            cls.state, secret=cls.secret, uris=cls.uris, chaos_enabled=False),
            state=cls.state, max_concurrent_requests=64)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def request(self, path, method="GET", body=None):
        return request_json(self.base, path, method, body)

    def test_healthz(self):
        status, body = self.request("/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")
        self.assertIsInstance(body["uptime_seconds"], int)

    def test_credentials_schema_and_defaults(self):
        status, body = self.request("/credentials", "POST", {})
        self.assertEqual(status, 200)
        self.assertEqual(set(body), {"username", "credential", "ttl_seconds", "uris"})
        self.assertTrue(body["username"].endswith(":anonymous"))
        self.assertEqual(body["ttl_seconds"], DEFAULT_TTL)
        self.assertEqual(body["uris"], self.uris)

    def test_ttl_clamping(self):
        status, body = self.request("/credentials", "POST", {"user_id": "alice", "ttl_seconds": 59})
        self.assertEqual(status, 200)
        self.assertEqual(body["ttl_seconds"], 60)
        status, body = self.request("/credentials", "POST", {"user_id": "alice", "ttl_seconds": 86_401})
        self.assertEqual(status, 200)
        self.assertEqual(body["ttl_seconds"], 86_400)

    def test_exact_hmac_sha1_vector(self):
        username = "1700000600:alice"
        actual = mint_credentials("alice", 600, secret=b"secret", uris=[], now=1_700_000_000)
        self.assertEqual(actual["username"], username)
        self.assertEqual(actual["credential"], "5PrY1fcLQr5jls8N4ZU7fEnmVNE=")

    def test_invalid_user_ids_are_rejected(self):
        for user_id in ("org:alice", "alice\nadmin", "a" * 65):
            with self.subTest(user_id=repr(user_id)):
                status, body = self.request("/credentials", "POST", {"user_id": user_id})
                self.assertEqual(status, 400)
                self.assertIn("user_id must be 1-64 characters", body["error"])

    def test_malformed_json(self):
        req = Request(self.base + "/credentials", data=b"{",
                      headers={"Content-Type": "application/json"})
        with self.assertRaises(HTTPError) as error:
            urlopen(req, timeout=2)
        with error.exception as response:
            self.assertEqual(response.code, 400)
            self.assertIn("error", json.load(response))

    def test_invalid_ttl(self):
        for ttl in (True, 1.5, "600", None):
            with self.subTest(ttl=ttl):
                status, _ = self.request("/credentials", "POST", {"ttl_seconds": ttl})
                self.assertEqual(status, 400)

    def test_crash_disabled(self):
        with patch("app.os._exit") as exit_process:
            self.assertEqual(self.request("/crash", "POST")[0], 404)
            exit_process.assert_not_called()

    def test_disconnect_before_request(self):
        with patch.object(self.server, "handle_error") as on_error:
            with socket.create_connection(self.server.server_address, timeout=2) as conn:
                conn.shutdown(socket.SHUT_WR)
                self.assertEqual(conn.recv(1), b"")
            on_error.assert_not_called()

    def test_draining_health(self):
        self.state.draining.set()
        status, body = self.request("/healthz")
        self.assertEqual(status, 503)
        self.assertEqual(body, {"status": "draining"})
        self.state.draining.clear()

    def test_busy_server_returns_503(self):
        state = ServiceState()
        started = threading.Event()
        release = threading.Event()
        server = Server(("127.0.0.1", 0), controlled_handler(state, started, release),
                        state=state, max_concurrent_requests=1)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        slow_result = {}
        slow_thread = threading.Thread(
            target=lambda: slow_result.setdefault("result", request_json(base, "/slow")), daemon=True
        )
        slow_thread.start()
        try:
            self.assertTrue(started.wait(2))
            logged = threading.Event()
            with patch("app.log_access", side_effect=lambda *args: logged.set()) as access:
                status, body = request_json(base, "/healthz")
                self.assertTrue(logged.wait(2))
                self.assertEqual(access.call_args.args[:3], (None, None, 503))
            self.assertEqual(status, 503)
            self.assertEqual(body, {"error": "server busy"})
            self.assertEqual(state.active_requests, 1)
            self.assertEqual(server.request_timeout, 5.0)
        finally:
            release.set()
            slow_thread.join(2)
            self.assertFalse(slow_thread.is_alive())
            self.assertEqual(slow_result.get("result"), (200, {"status": "finished"}))
            server.shutdown()
            server.server_close()
            thread.join(2)

    def test_shutdown_reports_draining_and_finishes_inflight_request(self):
        state = ServiceState()
        started = threading.Event()
        release = threading.Event()
        server = Server(("127.0.0.1", 0), controlled_handler(state, started, release),
                        state=state, max_concurrent_requests=4)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        slow_result = {}
        slow_thread = threading.Thread(
            target=lambda: slow_result.setdefault("result", request_json(base, "/slow")), daemon=True
        )
        slow_thread.start()
        try:
            self.assertTrue(started.wait(2))
            begin_shutdown(server, state)
            status, body = request_json(base, "/healthz")
            self.assertEqual(status, 503)
            self.assertEqual(body, {"status": "draining"})
            self.assertTrue(slow_thread.is_alive())
            release.set()
            slow_thread.join(2)
            self.assertFalse(slow_thread.is_alive())
            self.assertEqual(slow_result.get("result"), (200, {"status": "finished"}))
            thread.join(2)
            self.assertFalse(thread.is_alive())
        finally:
            release.set()
            if thread.is_alive():
                server.shutdown()
                thread.join(2)
            server.server_close()


if __name__ == "__main__":
    unittest.main()
