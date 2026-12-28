"""Tests for serve_http.py: token enforcement and Host-header validation.

These exercise the ASGI app in-process via starlette's TestClient — no server
is started and no container is run. TestClient is used as a context manager so
the mcp app's lifespan (task group) is initialized.
"""

from __future__ import annotations

import importlib.util
import os
import unittest

_HAS_STARLETTE = importlib.util.find_spec("starlette") is not None
_HAS_MCP = importlib.util.find_spec("mcp") is not None
if _HAS_STARLETTE:
    from starlette.testclient import TestClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVE = os.path.join(ROOT, "serve_http.py")
TOKEN = "a" * 40  # >= 32 characters
HOSTS = "127.0.0.1:8765,localhost:8765,172.17.0.1:8765"


def load_serve(token: str = TOKEN, hosts: str = HOSTS):
    """Load serve_http.py fresh with the given token/hosts environment."""
    os.environ["MCP_GATEWAY_TOKEN"] = token
    if hosts is None:
        os.environ.pop("MCP_ALLOWED_HOSTS", None)
    else:
        os.environ["MCP_ALLOWED_HOSTS"] = hosts
    spec = importlib.util.spec_from_file_location("serve_http_under_test", SERVE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@unittest.skipUnless(_HAS_STARLETTE and _HAS_MCP,
                     "requires starlette and mcp")
class TestTokenEnforcement(unittest.TestCase):
    def test_short_token_refuses_to_start(self):
        with self.assertRaises(SystemExit):
            load_serve(token="short")

    def test_missing_token_refuses_to_start(self):
        with self.assertRaises(SystemExit):
            load_serve(token="")

    def test_missing_allowed_hosts_refuses_to_start(self):
        with self.assertRaises(SystemExit):
            load_serve(hosts=None)

    def test_blank_allowed_hosts_refuses_to_start(self):
        with self.assertRaises(SystemExit):
            load_serve(hosts="  , ")

    def test_missing_authorization_gets_401(self):
        mod = load_serve()
        with TestClient(mod.guarded, base_url="http://localhost:8765") as c:
            self.assertEqual(c.get("/mcp").status_code, 401)

    def test_wrong_token_gets_401(self):
        mod = load_serve()
        with TestClient(mod.guarded, base_url="http://localhost:8765",
                        headers={"authorization": "Bearer wrong"}) as c:
            self.assertEqual(c.get("/mcp").status_code, 401)

    def test_correct_token_is_not_401(self):
        mod = load_serve()
        with TestClient(mod.guarded, base_url="http://localhost:8765",
                        headers={"authorization": f"Bearer {TOKEN}"}) as c:
            self.assertNotEqual(c.get("/mcp").status_code, 401)

    def test_health_needs_no_auth(self):
        mod = load_serve()
        with TestClient(mod.guarded, base_url="http://localhost:8765") as c:
            r = c.get("/health")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json(), {"status": "ok"})
            self.assertEqual(c.head("/health").status_code, 200)
            # /mcp still requires the bearer token
            self.assertEqual(c.get("/mcp").status_code, 401)

    def test_health_bypasses_host_check(self):
        mod = load_serve()
        with TestClient(mod.guarded, base_url="http://evil.com") as c:
            self.assertEqual(c.get("/health").status_code, 200)


@unittest.skipUnless(_HAS_STARLETTE and _HAS_MCP,
                     "requires starlette and mcp")
class TestHostHeader(unittest.TestCase):
    def test_unknown_host_is_rejected(self):
        mod = load_serve()
        with TestClient(mod.guarded, base_url="http://evil.com",
                        headers={"authorization": f"Bearer {TOKEN}"}) as c:
            self.assertEqual(c.get("/mcp").status_code, 421)

    def test_allowed_host_is_not_rejected(self):
        mod = load_serve()
        with TestClient(mod.guarded, base_url="http://localhost:8765",
                        headers={"authorization": f"Bearer {TOKEN}"}) as c:
            self.assertNotEqual(c.get("/mcp").status_code, 421)

    def test_docker_bridge_host_is_allowed(self):
        mod = load_serve()
        with TestClient(mod.guarded, base_url="http://172.17.0.1:8765",
                        headers={"authorization": f"Bearer {TOKEN}"}) as c:
            self.assertNotEqual(c.get("/mcp").status_code, 421)


if __name__ == "__main__":
    unittest.main()