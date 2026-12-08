"""Fixtures for the daemon-side invite short link (step 5 L1, plan ``step5-shortlink-plan.md``).

Decisions recorded here instead of inline:

* Rulings (t1rd 2026-12-08): (B) the access token never leaves the
  ``credentials`` package; the short link is minted through
  ``IdentityCredentialService().mint_invite_short_link(home, link, *, issuer,
  client_id, transport, endpoint, display_timeout, refresh_timeout)``, which
  takes the identity lock itself and returns an outcome with ``short`` and
  ``reason``.  Q10: a failure after the refresh intent is on disk is
  ``SHORT_LINK_RELOGIN_REQUIRED`` on the first attempt; a failure before it is
  ``SHORT_LINK_ISSUER_UNAVAILABLE``.  ``REASONS`` is the plan's §2.4 table.
* ``short_link`` looks the method up at call time, so a missing
  implementation fails each test on its own instead of breaking collection;
  races call ``require_short_link_port`` first so the red reason is the
  missing method, not a thread that never reached the issuer.
* The issuer is ``MintingIssuer`` from ``org_join_mint/support.py``; its
  ``mint`` helper is reused for the mint races.  Nothing here imports
  ``mobe.core.app.login.flow`` or ``tests/shell/login/oidc_merge`` (both go
  away in L2); the local refresh token is read through ``mobe.identity``, and
  the forwarding proxy and the redirecting issuer are copied here.
* ``JServer`` is the ``/j`` short-link service: it records each POST's body
  and headers and answers a configurable status, JSON payload, raw body or
  ``Location``.  ``DripServer`` sends a 201 header and then drips a body that
  never completes.  Both bind 127.0.0.1 only; no test reaches the internet.
* ``ThreadLockHolder`` holds the home's ``IdentityTransactionLock`` in another
  thread of this process, the daemon-side KP-270 contention.
"""

from __future__ import annotations

import hashlib
import http.client
import http.server
import json
import select
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from tests.daemon.identity.org_join_mint.support import (
    ACCESS_PREFIX,
    BODY_MARKERS,
    CLIENT_ID,
    FIRST_REFRESH,
    REFRESH_PREFIX,
    MintingIssuer,
    mint,
    seed_home,
)

__all__ = [
    "ACCESS_PREFIX",
    "BODY_MARKERS",
    "CLIENT_ID",
    "DripServer",
    "FIRST_REFRESH",
    "ForwardingProxy",
    "J_BODY_MARKER",
    "JServer",
    "LINK",
    "MintingIssuer",
    "PROXY_ENVIRONMENT_NAMES",
    "REASONS",
    "REFRESH_PREFIX",
    "RedirectingIssuer",
    "SHORT",
    "ThreadLockHolder",
    "UNREACHABLE",
    "assert_reason",
    "clear_proxy_environment",
    "local_refresh",
    "login_path",
    "mint",
    "seed_home",
    "require_short_link_port",
    "short_link",
    "target_sha",
]

LINK = "https://invite.mobe.invalid/join#v1.invite-secret-payload"
SHORT = "https://short.example.test/s/abc"
J_BODY_MARKER = "short-link-service-body-marker"
UNREACHABLE = "http://127.0.0.1:9"

REASONS = frozenset(
    {
        "SHORT_LINK_NOT_LOGGED_IN",
        "SHORT_LINK_RELOGIN_REQUIRED",
        "SHORT_LINK_TIMEOUT",
        "SHORT_LINK_TOO_LARGE",
        "SHORT_LINK_TARGET_MISMATCH",
        "SHORT_LINK_REDIRECT_REFUSED",
        "SHORT_LINK_FAILED",
        "SHORT_LINK_REFUSED",
        "SHORT_LINK_UNREACHABLE",
        "SHORT_LINK_INVALID_ANSWER",
        "SHORT_LINK_IDENTITY_BUSY",
        "SHORT_LINK_ISSUER_UNAVAILABLE",
        "SHORT_LINK_ISSUER_MISMATCH",
        "SHORT_LINK_IDENTITY_CHANGED",
    }
)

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


def target_sha(link: str = LINK) -> str:
    return hashlib.sha256(link.encode("utf-8")).hexdigest()


def clear_proxy_environment(monkeypatch) -> None:
    """Remove every proxy spelling so only what a test sets is present."""

    for name in PROXY_ENVIRONMENT_NAMES:
        monkeypatch.delenv(name, raising=False)


def login_path(home: Path) -> Path:
    return Path(home) / "secrets" / "login.json"


def local_refresh(home: Path) -> str | None:
    """The stored refresh token, or ``None`` when the credential is gone."""

    from mobe.identity import read_identity_credential

    if not login_path(home).exists():
        return None
    environ = {"MOBE_HOME": str(home), "MOBE_OWNER": ""}
    return read_identity_credential(environ, mobe_home=Path(home)).refresh_token


def short_link(
    home: Path,
    *,
    issuer: str,
    endpoint: str,
    link: str = LINK,
    client_id: str = CLIENT_ID,
    transport: Any = None,
    display_timeout: float = 10.0,
    refresh_timeout: float = 30.0,
) -> Any:
    """Drive the port method; ``transport`` defaults to a direct one."""

    from mobe.identity import HttpTransport, IdentityCredentialService

    service = IdentityCredentialService()
    return service.mint_invite_short_link(
        Path(home),
        link,
        issuer=issuer,
        client_id=client_id,
        transport=HttpTransport() if transport is None else transport,
        endpoint=endpoint,
        display_timeout=display_timeout,
        refresh_timeout=refresh_timeout,
    )


def require_short_link_port() -> None:
    """Fail on the missing method itself before a race starts any thread."""

    from mobe.identity import IdentityCredentialService

    assert callable(IdentityCredentialService().mint_invite_short_link)


def assert_reason(outcome: Any, reason: str | None, *, short: str | None = None) -> None:
    """The outcome carries exactly ``short`` and a fixed reason code."""

    assert outcome.reason == reason, repr(outcome)
    assert outcome.short == short, repr(outcome)
    if reason is not None:
        assert reason in REASONS


class _LoopbackServer:
    def __init__(self, handler: type[http.server.BaseHTTPRequestHandler]) -> None:
        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)


class JServer(_LoopbackServer):
    """The ``/j`` service: records POSTs and answers one configured reply."""

    def __init__(
        self,
        *,
        status: int = 201,
        payload: Any = None,
        raw: bytes | None = None,
        location: str | None = None,
    ) -> None:
        self.status = status
        self.payload = (
            {"short": SHORT, "targetSha256": target_sha()} if payload is None else payload
        )
        self.raw = raw
        self.location = location
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self._lock = threading.Lock()
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802 - http.server name
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode("utf-8", "replace")
                headers = {key.lower(): value for key, value in self.headers.items()}
                with owner._lock:
                    owner.requests.append((self.path, body, headers))
                raw = owner.raw if owner.raw is not None else json.dumps(owner.payload).encode()
                self.send_response(owner.status)
                self.send_header("Content-Type", "application/json")
                if owner.location is not None:
                    self.send_header("Location", owner.location)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802 - http.server name
                with owner._lock:
                    owner.requests.append((self.path, "", {"method": "GET"}))
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

        super().__init__(Handler)

    @property
    def endpoint(self) -> str:
        return self.url + "/j"

    def posted(self) -> list[tuple[str, str, dict[str, str]]]:
        with self._lock:
            return list(self.requests)


class DripServer(_LoopbackServer):
    """Answers 201 with a 4096-byte length, then drips 40 bytes every ~1.1 s."""

    def __init__(self) -> None:
        self.requests: list[str] = []
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802 - http.server name
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                owner.requests.append(self.path)
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", "4096")
                self.end_headers()
                for _ in range(5):
                    self.wfile.write(b" " * 40)
                    self.wfile.flush()
                    for _ in range(11):
                        if select.select([self.connection], [], [], 0.1)[0]:
                            return

        super().__init__(Handler)

    @property
    def endpoint(self) -> str:
        return self.url + "/j"


class RedirectingIssuer(_LoopbackServer):
    """An issuer whose discovery or token endpoint answers 302; ``hits`` logs all."""

    def __init__(self, *, redirect_discovery: bool) -> None:
        self.redirect_discovery = redirect_discovery
        self.hits: list[str] = []
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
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

            def _discovery(self) -> dict:
                return {
                    "issuer": owner.issuer,
                    "device_authorization_endpoint": owner.issuer + "/device",
                    "token_endpoint": owner.issuer + "/token",
                    "userinfo_endpoint": owner.issuer + "/userinfo",
                    "jwks_uri": owner.issuer + "/jwks",
                }

            def do_GET(self) -> None:  # noqa: N802 - http.server name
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
                            "refresh_token": "refresh-from-redirect-target",
                            "token_type": "Bearer",
                            "expires_in": 3600,
                        }
                    )
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

            def do_POST(self) -> None:  # noqa: N802 - http.server name
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                owner.hits.append("POST " + self.path)
                if self.path == "/token":
                    self._redirect("/elsewhere/token")
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

        super().__init__(Handler)
        self.issuer = self.url

    def followed(self) -> list[str]:
        return [hit for hit in self.hits if "/elsewhere/" in hit]

    def posts(self) -> list[str]:
        return [hit for hit in self.hits if hit.startswith("POST ")]


class ForwardingProxy(_LoopbackServer):
    """HTTP forward proxy: relays absolute-form requests and records them."""

    def __init__(self) -> None:
        seen: list[str] = []
        self.seen = seen

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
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


class ThreadLockHolder:
    """Hold ``home``'s identity lock in another thread until the context exits."""

    def __init__(self, home: Path) -> None:
        self.home = Path(home)
        self._held = threading.Event()
        self._release = threading.Event()
        self._thread = threading.Thread(target=self._hold, daemon=True)

    def _hold(self) -> None:
        from mobe.identity import IdentityTransactionLock

        with IdentityTransactionLock.acquire(self.home):
            self._held.set()
            self._release.wait(15)

    def __enter__(self) -> "ThreadLockHolder":
        self._thread.start()
        if not self._held.wait(10):
            raise AssertionError("lock holder never acquired the identity lock")
        return self

    def __exit__(self, *_exc: object) -> None:
        self._release.set()
        self._thread.join(10)
