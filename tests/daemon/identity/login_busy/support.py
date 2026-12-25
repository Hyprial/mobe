"""A loopback sign-in service whose token answers are scripted, and the four clients that refresh a login.

``Issuer.answers`` holds what the next token requests get; an empty script accepts the request and rotates
the refresh token.  A refused request leaves the token as it was.  ``token_calls`` lists the refresh tokens
received, so a test can tell that nothing was sent.  Values that must stay secret carry a marked prefix.
"""

from __future__ import annotations

from collections.abc import Callable
import http.server
import json
from pathlib import Path
import threading
from typing import Any
from urllib.parse import parse_qs, urlsplit

from mobe.core.domain.cells.kinds.user.onboarding.credentials.credential_store import (
    IdentityCredential, reserve_identity_generation, write_login_credential,
)
from mobe.identity import HttpTransport, IdentityCredentialService, MailboxPrincipal

from ..org_registry.support import OWNER, SECRET_REFRESH_PREFIX, UID, make_registry_claim_port, seed_bound_home

ORG = "12345678-1234-4234-8234-123456789abc"
BUSY_TEXT = "Too many requests. Please try again later."
LISTING = "/api/auth/mobe/org-registry/orgs"
CREATION = "/api/auth/mobe/org-request/mailbox"

Answer = tuple[int, bytes, dict[str, str]]


def busy(wait: str | None = "7", text: str = BUSY_TEXT) -> Answer:
    headers = {"Content-Type": "application/json"} | ({} if wait is None else {"X-Retry-After": wait})
    return 429, json.dumps({"message": text}).encode(), headers


class Issuer:
    def __init__(self) -> None:
        self.answers: list[Answer | Callable[[], Answer | None]] = []
        self.admit: Callable[[], Answer | None] = lambda: None
        self.token_calls: list[str] = []
        self.paths: list[str] = []
        self.valid: dict[str, int] = {}
        self.access: set[str] = set()
        self.documents: dict[str, Any] = {}
        self.serial = 0
        self.lifetime = 300
        self.lock = threading.Lock()
        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> Issuer:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)

    def home(self, root: Path, name: str = "one") -> Path:
        token = f"{SECRET_REFRESH_PREFIX}{name}-0"
        self.valid[token] = 0
        return seed_bound_home(root / name, self.url, refresh_token=token)

    def sign_in(self, home: Path) -> None:
        """Store a new login the way a sign-in does: a new token under a newly reserved generation."""

        generation = reserve_identity_generation(home)
        token = f"{SECRET_REFRESH_PREFIX}login-{generation}"
        self.valid[token] = 0
        write_login_credential(
            IdentityCredential(version=1, issuer=self.url, refresh_token=token,
                               obtained_at="2026-12-24T00:00:00+00:00", identity_generation=generation),
            home / "secrets" / "login.json",
        )

    def answer(self, token: str) -> Answer:
        with self.lock:
            self.token_calls.append(token)
            scripted = self.answers.pop(0) if self.answers else self.admit
        found = scripted() if callable(scripted) else scripted
        return self.accept(token) if found is None else found

    def accept(self, token: str) -> Answer:
        with self.lock:
            if self.valid.pop(token, None) is None:
                return 400, b'{"error":"invalid_grant"}', {"Content-Type": "application/json"}
            self.serial += 1
            rotated, access = f"{SECRET_REFRESH_PREFIX}{self.serial}", f"access-marker-{self.serial}"
            self.valid[rotated] = self.serial
            self.access.add(access)
        body = {"access_token": access, "refresh_token": rotated, "expires_in": self.lifetime}
        return 200, json.dumps(body).encode(), {"Content-Type": "application/json"}

    def _handler(self) -> type[http.server.BaseHTTPRequestHandler]:
        issuer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                return

            def reply(self, status: int, raw: bytes, headers: dict[str, str]) -> None:
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def handle_any(self) -> None:
                path = urlsplit(self.path).path
                issuer.paths.append(path)
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if path == "/.well-known/openid-configuration":
                    found: Any = {
                        "issuer": issuer.url, "token_endpoint": f"{issuer.url}/token",
                        "userinfo_endpoint": f"{issuer.url}/userinfo",
                        "device_authorization_endpoint": f"{issuer.url}/device",
                    }
                elif path == "/token":
                    answer = issuer.answer(parse_qs(raw.decode())["refresh_token"][0])
                    if answer[0] == 0:
                        self.close_connection = True
                        return
                    self.reply(*answer)
                    return
                elif self.headers.get("Authorization", "").removeprefix("Bearer ") not in issuer.access:
                    self.reply(401, b'{"error":"invalid_token"}', {})
                    return
                elif path.rsplit("/", 1)[-1] in issuer.documents:
                    found = issuer.documents[path.rsplit("/", 1)[-1]]
                elif path == LISTING:
                    found = {"orgs": []}
                else:
                    assert path == CREATION, path
                    found = {"capability": "mbc_" + "a" * 43, "mailboxId": "b" * 22, "createdAt": 1}
                self.reply(201 if path == CREATION else 200, json.dumps(found).encode(),
                           {"Content-Type": "application/json"})

            do_GET = do_POST = handle_any

        return Handler


def mailbox_port(home: Path, issuer: Issuer, transport: HttpTransport | None = None):
    return IdentityCredentialService().create_org_request_mailbox(
        home, transport=transport or HttpTransport(), resolve_principal=lambda: MailboxPrincipal(issuer.url, UID, OWNER, 1),
    )


def registry_call(home: Path, issuer: Issuer, transport: HttpTransport | None = None) -> Callable[[], Any]:
    port = make_registry_claim_port(home, issuer=issuer.url, transport=transport)
    return lambda: port.list_orgs(timeout=5)


def mailbox_call(home: Path, issuer: Issuer, transport: HttpTransport | None = None) -> Callable[[], Any]:
    port = mailbox_port(home, issuer, transport)
    return lambda: port.create_mailbox(ORG, timeout=5)


def mint_call(
    home: Path, issuer: Issuer, transport: HttpTransport | None = None, timeout: float = 5,
) -> Callable[[], Any]:
    return lambda: IdentityCredentialService().mint_org_join_proof(
        home, issuer=issuer.url, uid=f"u.{UID}", keys=lambda _issuer: {},
        transport=transport or HttpTransport(), timeout=timeout,
    )


def action_call(
    home: Path, issuer: Issuer, transport: HttpTransport | None = None, timeout: float = 5,
) -> Callable[[], Any]:
    return lambda: IdentityCredentialService().with_access_token(
        home, issuer=issuer.url, client_id="mobe", transport=transport or HttpTransport(),
        action=lambda _post, _get: "done", timeout=timeout,
    )


CLIENTS = {"registry": registry_call, "mailbox": mailbox_call, "mint": mint_call, "action": action_call}


def intent(home: Path) -> Path:
    return home / "secrets" / "refresh-intent.json"
