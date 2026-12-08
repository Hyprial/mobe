"""A rotating issuer that also issues RS256 ``id_token``s, for the org-join mint.

Decisions recorded here instead of inline:

* Copied from ``tests/shell/login/refresh/support.py`` (BetterAuth refresh
  semantics, ``refreshTokenReuseInterval = 0``) rather than imported, because
  the token answer must also carry an ``id_token`` whose shape each test
  controls.  Refresh, access and error-body values are long marked strings so
  leak assertions cannot pass or fail by accident on short values.
* The ``id_token`` header carries ``alg``/``kid`` only (no ``typ``), ``aud`` is
  ``mobe`` and ``iss`` is the fake's own origin, as BetterAuth answers.
  ``IdTokenShape`` changes one aspect per test; every token handed out is kept
  in ``issued_id_tokens`` so leak checks compare against the real value.
* The RSA keys are generated once per process; ``keys_provider`` is the
  ``KeysProvider`` a caller passes as ``keys`` (``issuer -> {kid: public key}``).
* ``seed_home`` writes ``<home>/secrets/login.json`` through the public
  ``write_identity_credential``; the invite short link and the mint must
  read the same file.
* ``short_link_access`` refreshes through the invite short link (step 5 L2:
  the CLI refresh wrapper is gone) and returns the access token the ``/j``
  service received as Bearer; ``invite_short_link/support.py`` imports this
  module, so the import is local to the function.
* ``mint`` builds a fresh ``IdentityCredentialService`` for every call and
  looks the method up at call time, so a missing implementation fails each
  test on its own instead of breaking collection.
* ``token_redirect`` / ``discovery_redirect`` answer the token request or the
  discovery document with a 302 to ``/elsewhere``; the token request is
  logged in ``received`` before the redirect, so the count still shows that
  the refresh left (KP-273 and the mint mapping, t1rd 2026-12-08).
* Handler threads are not daemon threads, so ``server_close`` joins a delayed
  token answer the client already gave up on and its socket is closed before
  the test ends (the suite's fd-hygiene check).
* ``uid`` is ``"u." + sub``: the org verifier compares ``expected_uid`` with
  that form and returns it as ``VerifiedPrincipal.uid``.
"""

from __future__ import annotations

import base64
import json
import os
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from mobe.identity import IdentityCredential, write_identity_credential

CLIENT_ID = "mobe"
SUB = "6f1c2d3e-4a5b-4c6d-8e9f-0a1b2c3d4e5f"
OTHER_SUB = "0a0b0c0d-1e1f-4a2b-8c3d-4e5f6a7b8c9d"
UID = "u." + SUB
OTHER_UID = "u." + OTHER_SUB
REFRESH_PREFIX = "refresh-secret-marker-"
ACCESS_PREFIX = "access-secret-marker-"
FIRST_REFRESH = REFRESH_PREFIX + "0"
ERROR_BODY = b"<html>issuer-error-body-marker</html>"
OAUTH_DESCRIPTION = "invalid refresh token issuer-oauth-description-marker"
BODY_MARKERS = ("issuer-error-body-marker", "issuer-oauth-description-marker")
KID = "kid-mint-primary"
OTHER_KID = "kid-mint-other"

_KEYS: dict[str, Any] = {}


def private_keys() -> dict[str, Any]:
    if not _KEYS:
        _KEYS["primary"] = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        _KEYS["other"] = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return _KEYS


def keys_provider(issuer_origin: str):
    """A ``KeysProvider`` that answers only for ``issuer_origin``."""

    def lookup(issuer: str):
        if issuer != issuer_origin:
            raise RuntimeError("unexpected issuer")
        return {KID: private_keys()["primary"].public_key()}

    return lookup


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _dump(value: dict) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode("utf-8")


@dataclass
class IdTokenShape:
    """How the next ``id_token`` looks; ``include=False`` omits it."""

    include: bool = True
    sub: str = SUB
    kid: str = KID
    sign_with: str = "primary"
    iat_offset: float = 0.0
    exp_after: float = 3600.0
    aud: str = CLIENT_ID
    iss: str | None = None


def sign_id_token(issuer: str, shape: IdTokenShape) -> str:
    now = time.time()
    claims = {
        "iss": issuer if shape.iss is None else shape.iss,
        "aud": shape.aud,
        "sub": shape.sub,
        "iat": int(now + shape.iat_offset),
        "exp": int(now + shape.exp_after),
    }
    header = {"alg": "RS256", "kid": shape.kid}
    signing_input = (_b64url(_dump(header)) + "." + _b64url(_dump(claims))).encode("ascii")
    signature = private_keys()[shape.sign_with].sign(
        signing_input, padding.PKCS1v15(), hashes.SHA256()
    )
    return signing_input.decode("ascii") + "." + _b64url(signature)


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
    discovery_redirect: bool = False
    token_redirect: bool = False
    id_token: IdTokenShape = field(default_factory=IdTokenShape)
    issued_id_tokens: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)


class MintingIssuer:
    """Run the fake on 127.0.0.1; use as a context manager."""

    def __init__(self) -> None:
        self.state = IssuerState()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = False
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> "MintingIssuer":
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

    @property
    def issued_id_tokens(self) -> list[str]:
        with self.state.lock:
            return list(self.state.issued_id_tokens)

    def keys(self):
        return keys_provider(self.issuer)

    def profile(self):
        from mobe.core.app.configuration.network_profile import NetworkProfile

        return NetworkProfile(org="acme", issuer=self.issuer, client_id=CLIENT_ID)

    def secrets(self) -> list[str]:
        """Every value that must never appear in text, logs or errors."""

        with self.state.lock:
            refresh = [FIRST_REFRESH] + [
                REFRESH_PREFIX + str(n) for n in range(1, self.state.issued + 1)
            ]
            access = [ACCESS_PREFIX + str(n) for n in range(1, self.state.issued + 1)]
            return refresh + access + list(self.state.issued_id_tokens)

    def wait_for_requests(self, count: int, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while len(self.received) < count:
            if time.monotonic() > deadline:
                raise AssertionError(f"issuer saw {len(self.received)} requests, wanted {count}")
            time.sleep(0.01)

    def _answer(self, token: str) -> tuple[int, Any]:
        state = self.state
        if token in state.revoked:
            state.revoked.add(state.active or "")
            state.active = None
            state.family_revoked = True
            return 400, {"error": "invalid_grant", "error_description": OAUTH_DESCRIPTION}
        if token != state.active:
            return 400, {"error": "invalid_grant", "error_description": OAUTH_DESCRIPTION}
        state.issued += 1
        state.revoked.add(token)
        state.active = REFRESH_PREFIX + str(state.issued)
        body: dict[str, Any] = {
            "access_token": ACCESS_PREFIX + str(state.issued),
            "refresh_token": state.active,
            "token_type": "Bearer",
            "expires_in": 3600,
        }
        if state.id_token.include:
            id_token = sign_id_token(self.issuer, state.id_token)
            state.issued_id_tokens.append(id_token)
            body["id_token"] = id_token
        return 200, body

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

            def _redirect(self) -> None:
                self.send_response(302)
                self.send_header("Location", fake.issuer + "/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802 - http.server name
                if urlsplit(self.path).path != "/.well-known/openid-configuration":
                    self._send(404, {"error": "not_found"})
                    return
                if fake.state.discovery_down:
                    self._send(503, ERROR_BODY, "text/html")
                    return
                if fake.state.discovery_redirect:
                    self._redirect()
                    return
                base = fake.issuer
                self._send(200, {
                    "issuer": base,
                    "token_endpoint": f"{base}/api/token",
                    "userinfo_endpoint": f"{base}/api/userinfo",
                    "device_authorization_endpoint": f"{base}/api/device-auth",
                    "jwks_uri": f"{base}/api/jwks",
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
                    if state.token_redirect:
                        self._redirect()
                        return
                    if state.token_status_override is not None:
                        self._send(state.token_status_override, ERROR_BODY, "text/html")
                        return
                    answer = fake._answer(token)
                    drop = state.drop_responses > 0
                    if drop:
                        state.drop_responses -= 1
                if drop:
                    self.close_connection = True
                    return
                self._send(*answer)

        return Handler


def seed_home(tmp_path: Path, issuer: str, *, generation: int = 3) -> Path:
    """A private home whose ``secrets/login.json`` holds ``FIRST_REFRESH``."""

    home = Path(tmp_path) / "home"
    secrets = home / "secrets"
    secrets.mkdir(parents=True)
    os.chmod(home, 0o700)
    os.chmod(secrets, 0o700)
    path = secrets / "login.json"
    write_identity_credential(
        IdentityCredential(
            version=1,
            issuer=issuer,
            refresh_token=FIRST_REFRESH,
            obtained_at="2026-12-01T00:00:00+00:00",
            identity_generation=generation,
        ),
        path,
    )
    os.chmod(path, 0o600)
    return home


def env_for(home: Path) -> dict[str, str]:
    return {"MOBE_HOME": str(home), "MOBE_OWNER": ""}


def local_refresh(home: Path) -> str:
    from mobe.identity import read_identity_credential

    return read_identity_credential(env_for(home), mobe_home=home).refresh_token


def mint(home: Path, *, issuer: str, keys, uid: str = UID, timeout: float = 10.0):
    from mobe.identity import HttpTransport, IdentityCredentialService

    service = IdentityCredentialService()
    return service.mint_org_join_proof(
        home,
        issuer=issuer,
        uid=uid,
        keys=keys,
        transport=HttpTransport(),
        timeout=timeout,
    )


def short_link_access(issuer: MintingIssuer, home: Path, *, timeout: float = 10.0) -> str | None:
    """Refresh through the invite short link; the Bearer ``/j`` received, if any."""

    from tests.daemon.identity.invite_short_link.support import JServer, short_link

    with JServer() as j:
        short_link(home, issuer=issuer.issuer, endpoint=j.endpoint, refresh_timeout=timeout)
        posted = j.posted()
    if not posted:
        return None
    return posted[0][2]["authorization"].removeprefix("Bearer ")


def org_errors():
    from mobe.core.domain.cells.kinds.org import interface

    return interface
