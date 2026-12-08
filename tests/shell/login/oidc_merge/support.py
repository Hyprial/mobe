"""Loopback fixtures for the one-OIDC-client merge (step 4).

Decision record:
- Every fixture here is self-contained so these red tests survive the removal
  of the CLI-side client (``mobe.core.app.login.oidc``) and of the older test
  helpers that patched it; nothing here imports that module or its seams.
- Credentials are seeded through the public ``mobe.identity`` write path and
  ``flow.credential_path``; no test reads or writes a real home.
- The redirecting issuer answers 302 on discovery or on the token endpoint and
  serves a valid answer at the redirect target, so following a redirect would
  be observable in ``followed()``.
- ``ForwardingProxy`` relays absolute-form HTTP requests and records each
  request line; it never reaches anything but loopback servers.
"""

from __future__ import annotations

import http.client
import http.server
import json
import threading
from pathlib import Path
from urllib.parse import urlsplit

REFRESH_TOKEN = "oidc-merge-refresh-1"
EVIL_REFRESH = "refresh-from-redirect-target"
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


def make_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    return home


def seed_credential(home: Path, issuer: str, *, refresh_token: str = REFRESH_TOKEN) -> Path:
    from mobe.core.app.login.flow import credential_path
    from mobe.identity import (
        CREDENTIAL_VERSION,
        IdentityCredential,
        write_identity_credential,
    )

    target = credential_path({"MOBE_HOME": str(home)}, mobe_home=home)
    write_identity_credential(
        IdentityCredential(
            version=CREDENTIAL_VERSION,
            issuer=issuer,
            refresh_token=refresh_token,
            obtained_at="2026-09-01T00:00:00+00:00",
            identity_generation=1,
        ),
        target,
    )
    return target


def profile_for(issuer: str, *, client_id: str = "mobe"):
    from mobe.daemon import NetworkProfile

    return NetworkProfile(org="acme", issuer=issuer, client_id=client_id)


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


class RedirectingIssuer(_LoopbackServer):
    """One origin whose discovery or token endpoint answers with a 302."""

    def __init__(self, *, redirect_discovery: bool) -> None:
        self.redirect_discovery = redirect_discovery
        self.hits: list[str] = []
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                return

            def _send_json(self, payload: dict) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _redirect(self, location: str) -> None:
                self.send_response(302)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _not_found(self) -> None:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _discovery(self) -> dict:
                return {
                    "issuer": owner.issuer,
                    "device_authorization_endpoint": owner.issuer + "/device",
                    "token_endpoint": owner.issuer + "/token",
                    "userinfo_endpoint": owner.issuer + "/userinfo",
                    "jwks_uri": owner.issuer + "/jwks",
                }

            def do_GET(self) -> None:
                owner.hits.append("GET " + self.path)
                if self.path == "/.well-known/openid-configuration":
                    if owner.redirect_discovery:
                        self._redirect("/elsewhere/openid-configuration")
                    else:
                        self._send_json(self._discovery())
                elif self.path == "/elsewhere/openid-configuration":
                    self._send_json(self._discovery())
                elif self.path == "/elsewhere/token":
                    self._send_json(
                        {
                            "access_token": "access-from-redirect-target",
                            "refresh_token": EVIL_REFRESH,
                            "token_type": "Bearer",
                            "expires_in": 3600,
                        }
                    )
                else:
                    self._not_found()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                owner.hits.append("POST " + self.path)
                if self.path == "/token":
                    self._redirect("/elsewhere/token")
                else:
                    self._not_found()

        super().__init__(Handler)
        self.issuer = self.url

    def followed(self) -> list[str]:
        return [hit for hit in self.hits if "/elsewhere/" in hit]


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
