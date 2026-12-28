"""Serve the icloud-linux MCP tools over HTTP, protected by a bearer token."""
import hmac
import os

import uvicorn
from mcp.server.transport_security import TransportSecuritySettings

from icloud_linux.mcp_server import mcp

TOKEN = os.environ.get("MCP_GATEWAY_TOKEN", "")
HOSTS = [
    h.strip() for h in os.environ.get("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()
]
if len(TOKEN) < 32:
    raise SystemExit("MCP_GATEWAY_TOKEN is missing or too short")
if not HOSTS:
    raise SystemExit("MCP_ALLOWED_HOSTS is missing or empty")

app = mcp.streamable_http_app(
    host="0.0.0.0",
    stateless_http=True,
    transport_security=TransportSecuritySettings(allowed_hosts=HOSTS),
)
EXPECTED = f"Bearer {TOKEN}".encode()


async def guarded(scope, receive, send):
    if scope["type"] == "http":
        path = scope["path"]
        method = scope["method"]
        if path == "/health" and method in ("GET", "HEAD"):
            # Unauthenticated liveness probe: never leaks Apple ID or
            # session state, and skips the bearer/Host checks.
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body",
                        "body": b'{"status": "ok"}\n' if method == "GET" else b""})
            return
        given = dict(scope["headers"]).get(b"authorization", b"")
        if not hmac.compare_digest(given, EXPECTED):
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"text/plain")]})
            await send({"type": "http.response.body", "body": b"unauthorized\n"})
            return
    await app(scope, receive, send)


if __name__ == "__main__":
    uvicorn.run(guarded, host="0.0.0.0", port=8765, access_log=False)