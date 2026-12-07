"""A BetterAuth-like issuer that revokes refresh tokens and the credential-service helpers.

Decisions recorded here instead of inline:

* ``RevokingIssuer`` copies the minimal parts of
  ``tests/daemon/identity/org_join_mint/support.py`` (``MintingIssuer``)
  instead of importing it: the fake must route POSTs by path and keep the
  refresh log apart from the revocation log, and no ``id_token`` is needed.
* BetterAuth 1.7.28 semantics (``authorize-*.mjs``, read from dist, untested
  live; ``refreshTokenReuseInterval = 0``):
  - revoking an unrevoked refresh answers 200 and marks it revoked;
  - revoking an already revoked refresh answers 400 and revokes the family;
  - a refresh grant with a revoked refresh answers ``invalid_grant`` and
    revokes the family.
  "Family" here is every refresh of the one fake user, so ``family_revoked``
  is the observable that a later use would log out every device.
* Every request is logged *before* any delay or override, so a timed-out or
  dropped request still counts.  ``redirect_hits`` counts requests to the
  302 target, which must stay 0 (KP-273: never follow a redirect).
* ``discovery_revocation`` is ``"same-origin"`` (default), ``"missing"`` or a
  full URL (the foreign-origin case passes another fake's endpoint).
* ``on_revoke`` runs inside the revocation handler before the answer; it may
  only record (an assert in the server thread never reaches pytest).
* Handler threads are not daemon threads, so ``server_close`` joins them:
  a delayed revocation that the client already gave up on still finishes and
  closes its socket before the test ends (the suite's fd-hygiene check).
* The refresh token is a long marked string so leak checks cannot pass or
  fail by accident.
* ``revoke`` builds a fresh ``IdentityCredentialService`` per call and looks
  ``revoke_refresh_token`` up at call time, so a missing implementation fails
  each test on its own (AttributeError) instead of breaking collection.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from mobe.identity import (
    AuthProfile,
    IdentityCredential,
    IdentityCredentialService,
    write_identity_credential,
)

CLIENT_ID = "mobe"
REFRESH_PREFIX = "refresh-revoke-secret-marker-"
ACCESS_PREFIX = "access-revoke-secret-marker-"
FIRST_REFRESH = REFRESH_PREFIX + "0"
ERROR_BODY = b"<html>issuer-error-body-marker</html>"
REVOKE_PATH = "/api/oauth2/revoke"
TOKEN_PATH = "/api/oauth2/token"
LANDING_PATH = "/landing"


@dataclass
class IssuerState:
    """What the fake believes and what it has seen."""

    active: str | None = FIRST_REFRESH
    revoked: set[str] = field(default_factory=set)
    issued: int = 0
    family_revoked: bool = False
    refresh_requests: list[str] = field(default_factory=list)
    revoke_requests: list[dict[str, str]] = field(default_factory=list)
    redirect_hits: int = 0
    discovery_revocation: str = "same-origin"
    revoke_status_override: int | None = None
    revoke_redirect: bool = False
    revoke_delay: float = 0.0
    token_drop_responses: int = 0
    on_revoke: Callable[[], None] | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


class RevokingIssuer:
    """Run the fake on 127.0.0.1; use as a context manager."""

    def __init__(self) -> None:
        self.state = IssuerState()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = False
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> "RevokingIssuer":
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
    def revocation_endpoint(self) -> str:
        return self.issuer + REVOKE_PATH

    @property
    def revoke_requests(self) -> list[dict[str, str]]:
        with self.state.lock:
            return [dict(item) for item in self.state.revoke_requests]

    @property
    def revoke_count(self) -> int:
        with self.state.lock:
            return len(self.state.revoke_requests)

    @property
    def refresh_requests(self) -> list[str]:
        with self.state.lock:
            return list(self.state.refresh_requests)

    @property
    def family_revoked(self) -> bool:
        with self.state.lock:
            return self.state.family_revoked

    @property
    def redirect_hits(self) -> int:
        with self.state.lock:
            return self.state.redirect_hits

    def profile(self):
        from mobe.core.app.configuration.network_profile import NetworkProfile

        return NetworkProfile(org="acme", issuer=self.issuer, client_id=CLIENT_ID)

    def auth_profile(self) -> AuthProfile:
        return AuthProfile(issuer=self.issuer, client_id=CLIENT_ID)

    def secrets(self) -> list[str]:
        with self.state.lock:
            refresh = [FIRST_REFRESH] + [
                REFRESH_PREFIX + str(n) for n in range(1, self.state.issued + 1)
            ]
            access = [ACCESS_PREFIX + str(n) for n in range(1, self.state.issued + 1)]
            return refresh + access

    def _revoke_family(self) -> None:
        state = self.state
        if state.active is not None:
            state.revoked.add(state.active)
        state.active = None
        state.family_revoked = True

    def _refresh_answer(self, token: str) -> tuple[int, Any]:
        state = self.state
        if token in state.revoked:
            self._revoke_family()
            return 400, {"error": "invalid_grant", "error_description": "revoked"}
        if token != state.active:
            return 400, {"error": "invalid_grant", "error_description": "unknown"}
        state.issued += 1
        state.revoked.add(token)
        state.active = REFRESH_PREFIX + str(state.issued)
        return 200, {
            "access_token": ACCESS_PREFIX + str(state.issued),
            "refresh_token": state.active,
            "token_type": "Bearer",
            "expires_in": 3600,
        }

    def _revoke_answer(self, form: dict[str, str]) -> tuple[int, Any]:
        state = self.state
        token = form.get("token", "")
        if token in state.revoked:
            if form.get("client_id") == CLIENT_ID:
                self._revoke_family()
            return 400, {"error": "invalid_request", "error_description": "revoked"}
        state.revoked.add(token)
        if token == state.active:
            state.active = None
        return 200, {}

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                return

            def _send(
                self,
                status: int,
                body: Any,
                content_type: str = "application/json",
                headers: dict[str, str] | None = None,
            ) -> None:
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(raw)))
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(raw)

            def _form(self) -> dict[str, str]:
                length = int(self.headers.get("Content-Length", "0"))
                parsed = parse_qs(self.rfile.read(length).decode())
                return {name: values[0] for name, values in parsed.items()}

            def do_GET(self) -> None:  # noqa: N802 - http.server name
                path = urlsplit(self.path).path
                if path == LANDING_PATH:
                    with fake.state.lock:
                        fake.state.redirect_hits += 1
                    self._send(200, {})
                    return
                if path != "/.well-known/openid-configuration":
                    self._send(404, {"error": "not_found"})
                    return
                base = fake.issuer
                document = {
                    "issuer": base,
                    "token_endpoint": base + TOKEN_PATH,
                    "userinfo_endpoint": f"{base}/api/oauth2/userinfo",
                    "device_authorization_endpoint": f"{base}/api/device-auth",
                    "jwks_uri": f"{base}/api/jwks",
                }
                mode = fake.state.discovery_revocation
                if mode == "same-origin":
                    document["revocation_endpoint"] = base + REVOKE_PATH
                elif mode != "missing":
                    document["revocation_endpoint"] = mode
                self._send(200, document)

            def do_POST(self) -> None:  # noqa: N802 - http.server name
                path = urlsplit(self.path).path
                form = self._form()
                if path == LANDING_PATH:
                    with fake.state.lock:
                        fake.state.redirect_hits += 1
                    self._send(200, {})
                    return
                if path == TOKEN_PATH:
                    self._token(form)
                    return
                if path == REVOKE_PATH:
                    self._revoke(form)
                    return
                self._send(404, {"error": "not_found"})

            def _token(self, form: dict[str, str]) -> None:
                state = fake.state
                with state.lock:
                    state.refresh_requests.append(form.get("refresh_token", ""))
                    answer = fake._refresh_answer(form.get("refresh_token", ""))
                    drop = state.token_drop_responses > 0
                    if drop:
                        state.token_drop_responses -= 1
                if drop:
                    self.close_connection = True
                    return
                self._send(*answer)

            def _revoke(self, form: dict[str, str]) -> None:
                state = fake.state
                with state.lock:
                    state.revoke_requests.append(dict(form))
                    hook = state.on_revoke
                    delay = state.revoke_delay
                if hook is not None:
                    hook()
                if delay:
                    time.sleep(delay)
                with state.lock:
                    if state.revoke_redirect:
                        self._send(
                            302, b"", "text/plain",
                            {"Location": fake.issuer + LANDING_PATH},
                        )
                        return
                    override = state.revoke_status_override
                    if override is not None:
                        if override < 500:
                            self._send(override, {"error": "invalid_client"})
                        else:
                            self._send(override, ERROR_BODY, "text/html")
                        return
                    answer = fake._revoke_answer(form)
                self._send(*answer)

        return Handler


def private_home(tmp_path: Path) -> Path:
    home = Path(tmp_path) / "home"
    secrets = home / "secrets"
    secrets.mkdir(parents=True)
    os.chmod(home, 0o700)
    os.chmod(secrets, 0o700)
    return home


def write_login(home: Path, issuer: str, *, refresh: str = FIRST_REFRESH) -> None:
    path = home / "secrets" / "login.json"
    write_identity_credential(
        IdentityCredential(
            version=1,
            issuer=issuer,
            refresh_token=refresh,
            obtained_at="2026-12-01T00:00:00+00:00",
            identity_generation=3,
        ),
        path,
    )
    os.chmod(path, 0o600)


def seed_home(tmp_path: Path, issuer: str) -> Path:
    """A private home whose ``secrets/login.json`` holds ``FIRST_REFRESH``."""

    home = private_home(tmp_path)
    write_login(home, issuer)
    return home


def env_for(home: Path) -> dict[str, str]:
    return {"MOBE_HOME": str(home), "MOBE_OWNER": ""}


def revoke(
    home: Path,
    *,
    issuer: str,
    client_id: str = CLIENT_ID,
    timeout: float = 3.0,
    lock_held: bool = False,
):
    from mobe.identity import HttpTransport

    service = IdentityCredentialService()
    method = getattr(service, "revoke_refresh_token")
    return method(
        home,
        issuer=issuer,
        client_id=client_id,
        transport=HttpTransport(),
        timeout=timeout,
        lock_held=lock_held,
    )


def cli_refresh(issuer: RevokingIssuer, home: Path, *, timeout: float = 5.0) -> str:
    from mobe.core.app.login.flow import refresh_access_token

    return refresh_access_token(
        issuer.profile(), environ=env_for(home), mobe_home=home, timeout=timeout
    )


def mint(home: Path, *, issuer: str, timeout: float = 5.0):
    from mobe.identity import HttpTransport

    def no_keys(_issuer: str) -> dict[str, object]:
        return {}

    return IdentityCredentialService().mint_org_join_proof(
        home,
        issuer=issuer,
        uid="u.subject-1",
        keys=no_keys,
        transport=HttpTransport(),
        timeout=timeout,
    )


def org_errors():
    from mobe.core.domain.cells.kinds.org import interface

    return interface


class ForeignLockHolder:
    """Hold ``home``'s identity lock from a child process (another daemon/CLI).

    ``IdentityTransactionLock.is_held_in_process`` is per process, so a holder
    in another thread of the test process would look like the bootstrap case.
    """

    _SCRIPT = (
        "import sys\n"
        "from pathlib import Path\n"
        "from mobe.identity import IdentityTransactionLock\n"
        "lock = IdentityTransactionLock.acquire(Path(sys.argv[1]))\n"
        "print('held', flush=True)\n"
        "sys.stdin.read()\n"
        "lock.close()\n"
    )

    def __init__(self, home: Path) -> None:
        self._home = home
        self._process: subprocess.Popen[str] | None = None

    def __enter__(self) -> "ForeignLockHolder":
        self._process = subprocess.Popen(
            [sys.executable, "-c", self._SCRIPT, str(self._home)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        line = self._process.stdout.readline() if self._process.stdout else ""
        if line.strip() != "held":
            self._process.kill()
            raise RuntimeError("the child did not take the identity lock")
        return self

    def __exit__(self, *_exc: object) -> None:
        process = self._process
        if process is None:
            return
        if process.stdin is not None:
            process.stdin.close()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(5)
