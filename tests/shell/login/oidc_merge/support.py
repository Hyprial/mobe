"""Loopback fixtures for the one-OIDC-client merge (step 4).

Decision record:
- Every fixture here is self-contained so these red tests survive the removal
  of the CLI-side client (``mobe.core.app.login.oidc``) and of the older test
  helpers that patched it; nothing here imports that module or its seams.
- Step 5 L2: the CLI refresh tests that used the redirecting issuer and the
  credential seeding are gone with the CLI refresh wrapper; their coverage
  lives in ``tests/daemon/identity/invite_short_link/``.
- ``ForwardingProxy`` relays absolute-form HTTP requests and records each
  request line; it never reaches anything but loopback servers.
"""

from __future__ import annotations

import http.client
import http.server
import threading
from urllib.parse import urlsplit

PROXY_ENVIRONMENT_NAMES = (
    "HTTP_PROXY",
    "http_proxy",
    "HTTPS_PROXY",
    "https_proxy",
    "ALL_PROXY",
    "all_proxy",
    "NO_PROXY",
    "no_proxy",
)


def clear_proxy_environment(monkeypatch) -> None:
    """Remove every proxy spelling so only what a test sets is present."""

    for name in PROXY_ENVIRONMENT_NAMES:
        monkeypatch.delenv(name, raising=False)


class _LoopbackServer:
    def __init__(self, handler: type[http.server.BaseHTTPRequestHandler]) -> None:
        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._server.shutdown()
        self._server.server_close()


class FixedTokenEndpoint(_LoopbackServer):
    """Answers every POST with HTTP 200 and one fixed raw body."""

    def __init__(self, body: bytes) -> None:
        self.hits: list[str] = []
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                owner.hits.append("POST " + self.path)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        super().__init__(Handler)


class ForwardingProxy(_LoopbackServer):
    """HTTP forward proxy: relays absolute-form requests and records them."""

    def __init__(self) -> None:
        seen: list[str] = []
        self.seen = seen

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                return

            def _relay(self) -> None:
                seen.append(f"{self.command} {self.path}")
                target = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else None
                upstream = http.client.HTTPConnection(target.hostname, target.port, timeout=10)
                try:
                    path = target.path + (f"?{target.query}" if target.query else "")
                    headers = {
                        key: value
                        for key, value in self.headers.items()
                        if key.lower() not in {"proxy-connection", "connection", "host"}
                    }
                    upstream.request(self.command, path, body=body, headers=headers)
                    response = upstream.getresponse()
                    payload = response.read()
                    self.send_response(response.status)
                    for key, value in response.getheaders():
                        if key.lower() not in {"transfer-encoding", "connection", "content-length"}:
                            self.send_header(key, value)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                finally:
                    upstream.close()

            do_GET = _relay  # noqa: N815
            do_POST = _relay  # noqa: N815

        super().__init__(Handler)
