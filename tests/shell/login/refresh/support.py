"""A rotating issuer with BetterAuth refresh semantics, for KP-270 / KP-271.

Behaviour mirrors ``@better-auth/oauth-provider`` 1.7.28 with
``refreshTokenReuseInterval = 0`` (the deployed setting): every refresh token
is single-use; a successful refresh revokes it and issues the next one; a
second use of a revoked token answers ``invalid_grant`` and revokes the whole
family (every refresh token of that user under the client).  The fake keeps
the tokens it received so a test can count requests and compare values.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from mobe.core.app.configuration.network_profile import NetworkProfile
from mobe.identity import identity_credential_path, read_identity_credential

CLIENT_ID = "mobe"
FIRST_REFRESH = "rt-0"


@dataclass
class IssuerState:
    """What the issuer believes; ``received`` lists posted refresh tokens."""

    active: str | None = FIRST_REFRESH
    revoked: set[str] = field(default_factory=set)
    issued: int = 0
    received: list[str] = field(default_factory=list)
    family_revoked: bool = False
    token_delay: float = 0.0
    drop_responses: int = 0
    token_status_override: int | None = None
    discovery_down: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


class RotatingIssuer:
    """Run the fake on 127.0.0.1; use as a context manager."""

    def __init__(self) -> None:
        self.state = IssuerState()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> "RotatingIssuer":
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)

    @property
    def issuer(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    @property
    def current(self) -> str | None:
        with self.state.lock:
            return self.state.active

    @property
    def received(self) -> list[str]:
        with self.state.lock:
            return list(self.state.received)

    def profile(self) -> NetworkProfile:
        return NetworkProfile(org="acme", issuer=self.issuer, client_id=CLIENT_ID)

    def wait_for_requests(self, count: int, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while len(self.received) < count:
            if time.monotonic() > deadline:
                raise AssertionError(f"issuer saw {self.received!r}, wanted {count}")
            time.sleep(0.01)

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                return

            def _send(self, status: int, body: Any, content_type: str = "application/json") -> None:
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802 - http.server name
                if urlsplit(self.path).path != "/.well-known/openid-configuration":
                    self._send(404, {"error": "not_found"})
                    return
                if fake.state.discovery_down:
                    self._send(503, b"<html>unavailable</html>", "text/html")
                    return
                base = fake.issuer
                self._send(200, {
                    "issuer": base,
                    "token_endpoint": f"{base}/api/token",
                    "userinfo_endpoint": f"{base}/api/userinfo",
                    "device_authorization_endpoint": f"{base}/api/device-auth",
                })

            def do_POST(self) -> None:  # noqa: N802 - http.server name
                length = int(self.headers.get("Content-Length", "0"))
                form = parse_qs(self.rfile.read(length).decode())
                token = (form.get("refresh_token") or [""])[0]
                state = fake.state
                with state.lock:
                    state.received.append(token)
                    delay = state.token_delay
                if delay:
                    time.sleep(delay)
                with state.lock:
                    if state.token_status_override is not None:
                        status = state.token_status_override
                        self._send(status, b"<html>bad gateway</html>", "text/html")
                        return
                    if token in state.revoked:
                        state.revoked.add(state.active or "")
                        state.active = None
                        state.family_revoked = True
                        answer = (400, {"error": "invalid_grant", "error_description": "invalid refresh token"})
                    elif token != state.active:
                        answer = (400, {"error": "invalid_grant", "error_description": "invalid refresh token"})
                    else:
                        state.issued += 1
                        state.revoked.add(token)
                        state.active = f"rt-{state.issued}"
                        answer = (200, {
                            "access_token": f"at-{state.issued}",
                            "refresh_token": state.active,
                            "token_type": "Bearer",
                            "expires_in": 3600,
                        })
                    drop = state.drop_responses > 0
                    if drop:
                        state.drop_responses -= 1
                if drop:
                    self.close_connection = True
                    return
                self._send(*answer)

        return Handler


def seed_home(tmp_path: Path, issuer: str, *, generation: int = 3) -> Path:
    """A private home whose credential holds ``FIRST_REFRESH``."""

    from mobe.identity import (
        CREDENTIAL_VERSION,
        IdentityCredential,
        write_identity_credential,
    )

    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    write_identity_credential(
        IdentityCredential(
            version=CREDENTIAL_VERSION,
            issuer=issuer,
            refresh_token=FIRST_REFRESH,
            obtained_at="2026-12-01T00:00:00+00:00",
            identity_generation=generation,
        ),
        identity_credential_path({"MOBE_HOME": str(home)}, mobe_home=home),
    )
    return home


def env_for(home: Path) -> dict[str, str]:
    return {"MOBE_HOME": str(home), "MOBE_OWNER": ""}


def local_refresh(home: Path) -> str:
    return read_identity_credential(env_for(home), mobe_home=home).refresh_token
