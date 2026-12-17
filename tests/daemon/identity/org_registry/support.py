# Decision record (E1 org-registry claim tests, 2026-12-14):
# - Isolated loopback HTTP fake implementing the BetterAuth OIDC token endpoint
#   and POST /api/auth/mobe/org-registry/orgs per org-registry-claim-checkpoint.md.
# - Uses opaque mobe access tokens (not JWTs), tracks all sent headers and
#   bodies, and never touches real credentials or external hosts.
"""Isolated fake BetterAuth org-registry + OIDC server for E1 adapter tests."""

from __future__ import annotations

from dataclasses import dataclass, field
import http.server
import json
from pathlib import Path
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit
import uuid

from mobe.identity import (
    HttpTransport,
    IdentityCredential,
    write_identity_credential,
)

OWNER = "alice-display"
OTHER_OWNER = "bob-display"
UID = "11111111-1111-4111-8111-111111111111"
OTHER_UID = "22222222-2222-4222-8222-222222222222"
SECRET_REFRESH_PREFIX = "refresh-org-registry-secret-"
SECRET_ACCESS_PREFIX = "opaque-mobe-access-secret-"
SECRET_ERROR_BODY_MARKER = "upstream-registry-secret-body-marker"


def is_uuid4(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return False
    return parsed.version == 4 and str(parsed) == value


@dataclass
class FakeOrgRegistryState:
    issuer: str = ""
    orgs_by_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    personal_by_creator: dict[str, str] = field(default_factory=dict)
    active_tokens: dict[str, str] = field(default_factory=dict)
    token_counter: int = 0
    token_requests: list[dict[str, str]] = field(default_factory=list)
    claim_requests: list[dict[str, Any]] = field(default_factory=list)
    next_claim_override: list[tuple[int, Any, dict[str, str]]] = field(default_factory=list)
    registry_response: tuple[int, Any] = field(default_factory=lambda: (200, {"orgs": []}))
    registry_routes: dict[tuple[str, str], tuple[int, Any]] = field(default_factory=dict)
    registry_requests: list[tuple[str, str, str, Any]] = field(default_factory=list)
    delay_claim_seconds: float = 0.0
    access_token_ttl: int = 120
    fail_token_status: int | None = None
    fail_token_body: dict[str, Any] | None = None
    on_claim_received: Any = None
    before_token_response: Any = None
    lock: threading.Lock = field(default_factory=threading.Lock)


class FakeBetterAuthOrgRegistryServer:
    """Loopback fake BetterAuth OIDC + org-registry HTTP server."""

    def __init__(self) -> None:
        self.state = FakeOrgRegistryState()
        state = self.state

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, _format: str, *_args: object) -> None:
                return None

            def _send_json(
                self,
                status: int,
                body: Any,
                extra_headers: dict[str, str] | None = None,
            ) -> None:
                if isinstance(body, (bytes, bytearray)):
                    raw = bytes(body)
                elif isinstance(body, str):
                    raw = body.encode("utf-8")
                else:
                    raw = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                if extra_headers:
                    for key, value in extra_headers.items():
                        self.send_header(key, value)
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                path = urlsplit(self.path).path
                if self._registry_route("GET", path, None):
                    return
                if path == "/.well-known/openid-configuration":
                    self._send_json(
                        200,
                        {
                            "issuer": state.issuer,
                            "token_endpoint": f"{state.issuer}/oauth2/token",
                            "device_authorization_endpoint": f"{state.issuer}/oauth2/device",
                            "userinfo_endpoint": f"{state.issuer}/oauth2/userinfo",
                            "jwks_uri": f"{state.issuer}/jwks.json",
                        },
                    )
                    return
                self._send_json(404, {"error": "not_found"})

            def do_POST(self) -> None:
                path = urlsplit(self.path).path
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b""
                if self._registry_route("POST", path, raw):
                    return
                if path == "/oauth2/token":
                    self._handle_token(raw)
                    return
                if path == "/api/auth/mobe/org-registry/orgs":
                    self._handle_claim(raw)
                    return
                self._send_json(404, {"error": "not_found"})

            def _registry_route(self, method: str, path: str, raw: bytes | None) -> bool:
                outcome = state.registry_routes.get((method, path))
                if method == "GET" and path == "/api/auth/mobe/org-registry/orgs":
                    outcome = state.registry_response
                if outcome is None and method == "POST" and path.endswith("/members/self"):
                    org_id = path.split("/")[-3]
                    if org_id in state.orgs_by_id:
                        outcome = (201, {"orgId": org_id, "memberUid": UID, "created": True})
                if outcome is None:
                    return False
                auth = self.headers.get("Authorization", "")
                state.registry_requests.append((method, path, auth, json.loads(raw) if raw else None))
                if auth.removeprefix("Bearer ") not in state.active_tokens:
                    self._send_json(401, {"error": "invalid_token"})
                else:
                    self._send_json(*outcome)
                return True

            def _handle_token(self, raw: bytes) -> None:
                form = {
                    k: v[0]
                    for k, v in parse_qs(raw.decode("utf-8"), keep_blank_values=True).items()
                }
                with state.lock:
                    state.token_requests.append(form)
                    if state.fail_token_status is not None:
                        self._send_json(
                            state.fail_token_status,
                            state.fail_token_body or {"error": "invalid_grant"},
                        )
                        return
                    state.token_counter += 1
                    idx = state.token_counter
                    access_token = f"{SECRET_ACCESS_PREFIX}{idx}"
                    refresh_token = f"{SECRET_REFRESH_PREFIX}{idx}"
                    state.active_tokens[access_token] = UID
                if state.before_token_response is not None:
                    state.before_token_response()
                self._send_json(
                    200,
                    {
                        "access_token": access_token,
                        "refresh_token": refresh_token,
                        "token_type": "Bearer",
                        "expires_in": state.access_token_ttl,
                    },
                )

            def _handle_claim(self, raw: bytes) -> None:
                auth_header = self.headers.get("Authorization", "")
                try:
                    parsed_body = json.loads(raw.decode("utf-8")) if raw else None
                except (UnicodeDecodeError, json.JSONDecodeError):
                    parsed_body = None
                callback = None
                delay = 0.0
                with state.lock:
                    state.claim_requests.append(
                        {
                            "authorization": auth_header,
                            "body": parsed_body,
                            "raw": raw.decode("utf-8", errors="replace"),
                            "headers": dict(self.headers.items()),
                        }
                    )
                    callback = state.on_claim_received
                    delay = state.delay_claim_seconds
                if callback is not None:
                    callback(parsed_body)
                if delay > 0:
                    time.sleep(delay)
                with state.lock:
                    if state.next_claim_override:
                        status, body, extra = state.next_claim_override.pop(0)
                        self._send_json(status, body, extra)
                        return
                    if not auth_header.startswith("Bearer "):
                        self._send_json(
                            401,
                            {
                                "error": "invalid_token",
                                "error_description": SECRET_ERROR_BODY_MARKER,
                            },
                        )
                        return
                    token = auth_header.removeprefix("Bearer ")
                    creator = state.active_tokens.get(token)
                    if creator is None:
                        self._send_json(
                            401,
                            {
                                "error": "invalid_token",
                                "error_description": SECRET_ERROR_BODY_MARKER,
                            },
                        )
                        return
                    if not isinstance(parsed_body, dict) or set(parsed_body) != {"id", "type"}:
                        self._send_json(
                            400,
                            {
                                "error": "invalid_request",
                                "error_description": SECRET_ERROR_BODY_MARKER,
                            },
                        )
                        return
                    org_id = parsed_body.get("id")
                    org_type = parsed_body.get("type")
                    if not is_uuid4(org_id) or org_type not in ("personal", "group"):
                        self._send_json(
                            400,
                            {
                                "error": "invalid_request",
                                "error_description": SECRET_ERROR_BODY_MARKER,
                            },
                        )
                        return
                    existing = state.orgs_by_id.get(org_id)
                    if existing is not None:
                        if existing["creator"] != creator:
                            self._send_json(409, {"error": "org_id_conflict"})
                            return
                        if existing["type"] != org_type:
                            self._send_json(409, {"error": "org_type_mismatch"})
                            return
                        self._send_json(200, {"outcome": "existing", "org": dict(existing)})
                        return
                    if org_type == "personal":
                        winner_id = state.personal_by_creator.get(creator)
                        if winner_id is not None:
                            winner = state.orgs_by_id[winner_id]
                            self._send_json(
                                409,
                                {
                                    "error": "personal_org_exists",
                                    "error_description": "personal organization already exists",
                                    "org": dict(winner),
                                },
                            )
                            return
                    row = {
                        "id": org_id,
                        "type": org_type,
                        "creator": creator,
                        "createdAt": int(time.time() * 1000),
                        "joinAddress": None,
                    }
                    state.orgs_by_id[org_id] = row
                    if org_type == "personal":
                        state.personal_by_creator[creator] = org_id
                    self._send_json(201, {"outcome": "created", "org": dict(row)})

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        host, port = self._server.server_address
        self.issuer = f"http://{host}:{port}"
        self.state.issuer = self.issuer
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="fake-org-registry-http",
            daemon=True,
        )

    def __enter__(self) -> FakeBetterAuthOrgRegistryServer:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


def seed_bound_home(
    root: Path,
    issuer: str,
    *,
    owner: str = OWNER,
    uid: str = UID,
    generation: int = 1,
    refresh_token: str = f"{SECRET_REFRESH_PREFIX}0",
) -> Path:
    home = root / "home"
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    settings = {
        "version": 1,
        "owner": owner,
        "identityMode": "oidc",
        "identityIssuer": issuer,
        "userId": uid,
        "homeAccount": {
            "issuer": issuer,
            "userId": uid,
            "owner": owner,
        },
    }
    (home / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    write_identity_credential(
        IdentityCredential(
            version=1,
            issuer=issuer,
            refresh_token=refresh_token,
            obtained_at="2026-12-14T00:00:00+00:00",
            identity_generation=generation,
        ),
        home / "secrets" / "login.json",
    )
    return home


def make_registry_claim_port(
    home: Path,
    *,
    issuer: str,
    uid: str = UID,
    owner: str = OWNER,
    generation: int | None = 1,
    transport: HttpTransport | None = None,
    validate_locator=None,
):
    from mobe.identity import IdentityCredentialService, MailboxPrincipal

    return IdentityCredentialService().create_org_registry_claim(
        home,
        resolve_principal=lambda: MailboxPrincipal(
            issuer=issuer, uid=uid, owner=owner, generation=generation
        ),
        transport=transport or HttpTransport(),
        validate_locator=validate_locator,
    )
