import base64
import hashlib
import hmac
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app import DEFAULT_TTL, ServiceState, make_handler, mint_credentials


class HandlerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.secret = b"test-secret"
        cls.uris = ["stun:test.local:3478", "turn:test.local:3478?transport=udp"]
        cls.state = ServiceState()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(
            cls.state, secret=cls.secret, uris=cls.uris, chaos_enabled=False))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def request(self, path, method="GET", body=None):
        data = None if body is None else json.dumps(body).encode()
        req = Request(self.base + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            response = urlopen(req, timeout=2)
        except HTTPError as exc:
            status, body = exc.code, json.loads(exc.read())
            exc.close()
            return status, body
        return response.status, json.loads(response.read())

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

    def test_user_id_with_colon_is_rejected(self):
        status, body = self.request("/credentials", "POST", {"user_id": "org:alice"})
        self.assertEqual(status, 400)
        self.assertIn("user_id must not contain ':'", body["error"])

    def test_ttl_clamping(self):
        self.assertEqual(mint_credentials(ttl_seconds=1, secret=self.secret, uris=[])["ttl_seconds"], 60)
        self.assertEqual(mint_credentials(ttl_seconds=999_999, secret=self.secret, uris=[])["ttl_seconds"], 86_400)

    def test_exact_hmac_sha1_vector(self):
        username = "1700000600:alice"
        actual = mint_credentials("alice", 600, secret=b"secret", uris=[], now=1_700_000_000)
        expected = base64.b64encode(hmac.new(b"secret", username.encode(), hashlib.sha1).digest()).decode()
        self.assertEqual(actual["username"], username)
        self.assertEqual(actual["credential"], expected)

    def test_draining_health(self):
        self.state.draining.set()
        status, body = self.request("/healthz")
        self.assertEqual(status, 503)
        self.assertEqual(body, {"status": "draining"})
        self.state.draining.clear()


if __name__ == "__main__":
    unittest.main()
