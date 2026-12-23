"""Red-first tests for BetterAuth HTTP v1 mailbox wire contract and RS256 JWKS RequestVerifierPort."""

from __future__ import annotations

import base64
import http.server
import json
import logging
from pathlib import Path
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
import pytest

from mobe.core.app.daemon_wiring import (
    org_request_mailbox_factory,
    org_request_verifier_factory,
)
from mobe.core.app.identity.jwks import (
    JwksMailboxRequestVerifier,
    MailboxRequestInvalid,
    MailboxVerifierUnavailable,
    VerifiedMailboxRequest,
)
from mobe.identity import HttpTransport, IdentityCredentialService
from mobe.identity.interface import (
    MailboxClosed,
    MailboxConflict,
    MailboxCreated,
    MailboxPrincipal,
    MailboxRequestItem,
)
from mobe.core.domain.cells.kinds.user.interface import (
    MailboxClosedError,
    MailboxNotFound,
    MailboxRateLimited,
)
from mobe.core.domain.cells.kinds.user.interface import (
    MailboxNotLoggedIn,
    MailboxPrincipalMismatch,
    MailboxUnauthorized,
)

from .support import (
    ORG_ID,
    OTHER_OWNER,
    OTHER_UID,
    OWNER,
    RedirectTrapServer,
    SECRET_ERROR_BODY_MARKER,
    SECRET_REFRESH_PREFIX,
    UID,
    seed_bound_home,
)

V1_BASE = "/api/auth/mobe/org-request"
V1_WIRE_DEVICE_KEY = "BObLOjDyMfnPB7CWa2G8u6yRkjuG7e8Khl2GxPMinP0"
V1_NODEKEY = f"nodekey:{base64.urlsafe_b64decode(V1_WIRE_DEVICE_KEY + '=').hex()}"
V1_SECOND_WIRE_KEY = "CObLOjDyMfnPB7CWa2G8u6yRkjuG7e8Khl2GxPMinP0"
V1_SECOND_NODEKEY = f"nodekey:{base64.urlsafe_b64decode(V1_SECOND_WIRE_KEY + '=').hex()}"
V1_NONCE = "6C4x3t3oY0VprR2oFc1nAg"
V1_REPLY_CT = base64.urlsafe_b64encode(b"sealed-org-join-reply-ciphertext-v11").rstrip(b"=").decode("ascii")
OPAQUE_ACCESS_PREFIX = "opaque-mobe-access-"
CAP_PREFIX = "mbc_A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t01"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _rsa_jwk(private_key: rsa.RSAPrivateKey, kid: str) -> dict[str, str]:
    numbers = private_key.public_key().public_numbers()
    e_bytes = numbers.e.to_bytes((numbers.e.bit_length() + 7) // 8, "big")
    n_bytes = numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big")
    return {
        "kty": "RSA",
        "use": "sig",
        "alg": "RS256",
        "kid": kid,
        "n": _b64url(n_bytes),
        "e": _b64url(e_bytes),
    }


def _sign_rs256_jwt(
    private_key: rsa.RSAPrivateKey,
    header: dict[str, Any],
    payload: dict[str, Any],
) -> str:
    h_seg = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_seg = _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_seg}.{p_seg}".encode("ascii")
    sig = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{h_seg}.{p_seg}.{_b64url(sig)}"


class BetterAuthV1StubServer:
    """Real loopback server implementing mailbox-http-contract.md v1 verbatim."""

    def __init__(self) -> None:
        self.key_primary = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.key_rotated = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.active_kid = "kid-1"
        self.active_key = self.key_primary
        self.jwks_keys = [_rsa_jwk(self.key_primary, "kid-1")]
        self.active_refresh = f"{SECRET_REFRESH_PREFIX}0"
        self.refresh_counter = 0
        self.access_token_ttl = 300
        self.issued_access_tokens: set[str] = set()
        self.issued_capabilities: list[str] = []
        self.purposes: list[str] = []
        self.mailboxes: dict[str, dict[str, Any]] = {}
        self.requests: dict[str, dict[str, Any]] = {}
        self.idempotency: dict[tuple[str, str, str], str] = {}
        self.received: list[dict[str, Any]] = []
        self.force_once: dict[str, list[tuple[int, dict[str, Any], dict[str, str]]]] = {}
        self.redirect_paths: set[str] = set()
        self.redirect_target: str | None = None
        self.include_preferred_username = True
        self.override_proof_sub: str | None = None
        self.override_proof_username: str | None = None
        self.now_sec = int(time.time())
        self._lock = threading.Lock()
        self._mbx_seq = 0
        self._req_seq = 0
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _send(
                self, status: int, body: Any, headers: dict[str, str] | None = None
            ) -> None:
                raw = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(raw)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def _read(self) -> bytes:
                length = int(self.headers.get("Content-Length") or "0")
                return self.rfile.read(length) if length > 0 else b""

            def _handle(self) -> None:
                parsed = urlsplit(self.path)
                path = parsed.path
                query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
                raw = self._read()
                headers = {k.lower(): v for k, v in self.headers.items()}
                with outer._lock:
                    outer.received.append(
                        {
                            "method": self.command,
                            "path": path,
                            "query": query,
                            "headers": headers,
                            "raw_body": raw.decode("utf-8", "replace"),
                        }
                    )
                    if path in outer.redirect_paths and outer.redirect_target:
                        self.send_response(302)
                        self.send_header("Location", outer.redirect_target)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    once = outer.force_once.get(path)
                    if once:
                        st, payload, extra_h = once.pop(0)
                        self._send(st, payload, extra_h)
                        return

                if path == "/.well-known/openid-configuration":
                    self._send(
                        200,
                        {
                            "issuer": outer.issuer,
                            "device_authorization_endpoint": f"{outer.issuer}/api/auth/device",
                            "token_endpoint": f"{outer.issuer}/api/auth/token",
                            "userinfo_endpoint": f"{outer.issuer}/api/auth/userinfo",
                            "jwks_uri": f"{outer.issuer}/api/auth/jwks",
                        },
                    )
                    return
                if path == "/api/auth/jwks":
                    with outer._lock:
                        self._send(200, {"keys": list(outer.jwks_keys)})
                    return
                if path == "/api/auth/token":
                    self._handle_token(raw)
                    return
                if path == f"{V1_BASE}/mailbox" and self.command == "POST":
                    self._handle_create(headers, raw)
                    return
                if path == f"{V1_BASE}/mailbox/close" and self.command == "POST":
                    self._handle_close(headers)
                    return
                if path == f"{V1_BASE}/request" and self.command == "POST":
                    self._handle_post(headers, raw)
                    return
                if path == f"{V1_BASE}/mailbox/requests" and self.command == "GET":
                    self._handle_list(headers, query)
                    return
                if path.startswith(f"{V1_BASE}/request/") and path.endswith("/reply") and self.command == "POST":
                    req_id = path[len(f"{V1_BASE}/request/") : -len("/reply")]
                    self._handle_reply(headers, req_id, raw)
                    return
                if path.startswith(f"{V1_BASE}/request/") and self.command == "GET":
                    req_id = path[len(f"{V1_BASE}/request/") :]
                    self._handle_read(headers, req_id)
                    return
                self._send(404, {"error": "not_found"})

            def _handle_token(self, raw: bytes) -> None:
                form = {k: v[0] for k, v in parse_qs(raw.decode("utf-8")).items()}
                with outer._lock:
                    if form.get("refresh_token") != outer.active_refresh:
                        self._send(400, {"error": "invalid_grant"})
                        return
                    outer.refresh_counter += 1
                    rotated = f"{SECRET_REFRESH_PREFIX}{outer.refresh_counter}"
                    access = f"{OPAQUE_ACCESS_PREFIX}{outer.refresh_counter}"
                    outer.active_refresh = rotated
                    outer.issued_access_tokens.add(access)
                    self._send(
                        200,
                        {
                            "access_token": access,
                            "refresh_token": rotated,
                            "token_type": "Bearer",
                            "expires_in": outer.access_token_ttl,
                        },
                    )

            def _check_access(self, headers: dict[str, str]) -> bool:
                auth = headers.get("authorization", "")
                if not auth.startswith("Bearer "):
                    self._send(401, {"error": "invalid_token"})
                    return False
                tok = auth.removeprefix("Bearer ")
                with outer._lock:
                    if tok not in outer.issued_access_tokens:
                        self._send(401, {"error": "invalid_token"})
                        return False
                return True

            def _check_cap(self, headers: dict[str, str]) -> dict[str, Any] | None:
                auth = headers.get("authorization", "")
                if not auth.startswith("Bearer "):
                    self._send(401, {"error": "invalid_capability"})
                    return None
                cap = auth.removeprefix("Bearer ")
                with outer._lock:
                    for box in outer.mailboxes.values():
                        if box["capability"] == cap:
                            return box
                self._send(401, {"error": "invalid_capability"})
                return None

            def _handle_create(self, headers: dict[str, str], raw: bytes) -> None:
                if not self._check_access(headers):
                    return
                body = json.loads(raw or b"null")
                if body not in ({"purpose": "invite"}, {"purpose": "public"}):
                    self._send(400, {"error": "invalid_request"})
                    return
                outer.purposes.append(body["purpose"])
                with outer._lock:
                    outer._mbx_seq += 1
                    mbx_id = f"q8Xkz2V0dG5vY0FJc2xQ{outer._mbx_seq:02d}"
                    cap = f"{CAP_PREFIX}{outer._mbx_seq:02d}"
                    outer.issued_capabilities.append(cap)
                    created_ms = outer.now_sec * 1000
                    outer.mailboxes[mbx_id] = {
                        "mailboxId": mbx_id,
                        "capability": cap,
                        "closed": False,
                        "createdAt": created_ms,
                    }
                self._send(
                    201,
                    {"mailboxId": mbx_id, "capability": cap, "createdAt": created_ms},
                )

            def _handle_close(self, headers: dict[str, str]) -> None:
                box = self._check_cap(headers)
                if box is None:
                    return
                with outer._lock:
                    box["closed"] = True
                    for req in outer.requests.values():
                        if req["mailboxId"] == box["mailboxId"] and req["status"] == "pending":
                            req["status"] = "closed"
                self._send(200, {"mailboxId": box["mailboxId"], "closed": True})

            def _handle_post(self, headers: dict[str, str], raw: bytes) -> None:
                if not self._check_access(headers):
                    return
                body = json.loads(raw.decode("utf-8"))
                if set(body) != {"mailboxId", "devicePublicKey", "nonce"}:
                    self._send(400, {"error": "invalid_request"})
                    return
                mbx_id = body["mailboxId"]
                dpk = body["devicePublicKey"]
                nonce = body["nonce"]
                with outer._lock:
                    box = outer.mailboxes.get(mbx_id)
                    if box is None:
                        self._send(404, {"error": "mailbox_not_found"})
                        return
                    if box["closed"]:
                        self._send(410, {"error": "mailbox_closed"})
                        return
                    key = (mbx_id, UID, dpk)
                    existing_id = outer.idempotency.get(key)
                    if (
                        existing_id is not None
                        and outer.requests[existing_id]["status"] in ("pending", "replied")
                    ):
                        row = outer.requests[existing_id]
                        self._send(
                            200,
                            {
                                "requestId": row["requestId"],
                                "mailboxId": row["mailboxId"],
                                "status": row["status"],
                                "createdAt": row["createdAt"],
                                "expiresAt": row["expiresAt"],
                            },
                        )
                        return
                    outer._req_seq += 1
                    req_id = f"c2hvaW5fb3JnX3JlcXVl{outer._req_seq:02d}"
                    created_ms = outer.now_sec * 1000
                    expires_ms = created_ms + 86_400_000
                    outer.idempotency[key] = req_id
                    outer.requests[req_id] = {
                        "requestId": req_id,
                        "mailboxId": mbx_id,
                        "uid": UID,
                        "preferred_username": OWNER,
                        "devicePublicKey": dpk,
                        "nonce": nonce,
                        "status": "pending",
                        "createdAt": created_ms,
                        "expiresAt": expires_ms,
                        "repliedAt": None,
                        "replyCiphertext": None,
                        "reason": None,
                    }
                self._send(
                    201,
                    {
                        "requestId": req_id,
                        "mailboxId": mbx_id,
                        "status": "pending",
                        "createdAt": created_ms,
                        "expiresAt": expires_ms,
                    },
                )

            def _mint_proof(self, row: dict[str, Any]) -> str:
                claims: dict[str, Any] = {
                    "iss": outer.issuer,
                    "aud": "mobe-org-request-authority",
                    "sub": outer.override_proof_sub or row["uid"],
                    "requestId": row["requestId"],
                    "mailboxId": row["mailboxId"],
                    "devicePublicKey": row["devicePublicKey"],
                    "nonce": row["nonce"],
                    "jti": f"jti-{row['requestId']}-{outer.now_sec}",
                    "iat": outer.now_sec,
                    "exp": outer.now_sec + 300,
                }
                if outer.include_preferred_username:
                    claims["preferred_username"] = (
                        outer.override_proof_username or row["preferred_username"]
                    )
                return _sign_rs256_jwt(
                    outer.active_key,
                    {
                        "alg": "RS256",
                        "typ": "mobe-org-request-proof+jwt",
                        "kid": outer.active_kid,
                    },
                    claims,
                )

            def _handle_list(
                self, headers: dict[str, str], query: dict[str, str]
            ) -> None:
                box = self._check_cap(headers)
                if box is None:
                    return
                with outer._lock:
                    if box["closed"]:
                        self._send(410, {"error": "mailbox_closed"})
                        return
                    want_status = query.get("status", "pending")
                    items = []
                    for row in outer.requests.values():
                        if row["mailboxId"] != box["mailboxId"]:
                            continue
                        if want_status == "pending" and row["status"] != "pending":
                            continue
                        items.append(
                            {
                                "requestId": row["requestId"],
                                "uid": row["uid"],
                                "devicePublicKey": row["devicePublicKey"],
                                "nonce": row["nonce"],
                                "status": row["status"],
                                "createdAt": row["createdAt"],
                                "expiresAt": row["expiresAt"],
                                "repliedAt": row["repliedAt"],
                                "proof": (
                                    self._mint_proof(row)
                                    if row["status"] == "pending"
                                    else None
                                ),
                            }
                        )
                self._send(200, {"mailboxId": box["mailboxId"], "requests": items})

            def _handle_reply(
                self, headers: dict[str, str], req_id: str, raw: bytes
            ) -> None:
                box = self._check_cap(headers)
                if box is None:
                    return
                body = json.loads(raw.decode("utf-8"))
                decision = body.get("decision")
                with outer._lock:
                    if box["closed"]:
                        self._send(410, {"error": "mailbox_closed"})
                        return
                    row = outer.requests.get(req_id)
                    if row is None or row["mailboxId"] != box["mailboxId"]:
                        self._send(404, {"error": "request_not_found"})
                        return
                    if decision == "approve":
                        if set(body) != {"decision", "replyCiphertext"}:
                            self._send(400, {"error": "invalid_request"})
                            return
                        if row["status"] == "replied" and row["replyCiphertext"] == body["replyCiphertext"]:
                            self._send(
                                200,
                                {
                                    "requestId": req_id,
                                    "status": "replied",
                                    "repliedAt": row["repliedAt"],
                                },
                            )
                            return
                        if row["status"] != "pending":
                            self._send(
                                409,
                                {"error": "request_not_pending", "status": row["status"]},
                            )
                            return
                        row["status"] = "replied"
                        row["replyCiphertext"] = body["replyCiphertext"]
                        row["repliedAt"] = outer.now_sec * 1000
                        self._send(
                            201,
                            {
                                "requestId": req_id,
                                "status": "replied",
                                "repliedAt": row["repliedAt"],
                            },
                        )
                        return
                    if decision == "refuse":
                        if set(body) != {"decision", "reason"}:
                            self._send(400, {"error": "invalid_request"})
                            return
                        if row["status"] != "pending":
                            self._send(
                                409,
                                {"error": "request_not_pending", "status": row["status"]},
                            )
                            return
                        row["status"] = "refused"
                        row["reason"] = body["reason"]
                        row["repliedAt"] = outer.now_sec * 1000
                        self._send(
                            201,
                            {
                                "requestId": req_id,
                                "status": "refused",
                                "repliedAt": row["repliedAt"],
                            },
                        )
                        return
                    self._send(400, {"error": "invalid_request"})

            def _handle_read(self, headers: dict[str, str], req_id: str) -> None:
                if not self._check_access(headers):
                    return
                with outer._lock:
                    row = outer.requests.get(req_id)
                    if row is None:
                        self._send(404, {"error": "request_not_found"})
                        return
                    payload = {
                        "requestId": row["requestId"],
                        "mailboxId": row["mailboxId"],
                        "status": row["status"],
                        "createdAt": row["createdAt"],
                        "expiresAt": row["expiresAt"],
                        "repliedAt": row["repliedAt"],
                        "replyCiphertext": row["replyCiphertext"],
                        "reason": row["reason"],
                    }
                self._send(200, payload)

            do_GET = _handle
            do_POST = _handle

            def log_message(self, _format: str, *_args: Any) -> None:
                return None

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.issuer = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def rotate_key(self) -> None:
        with self._lock:
            self.active_kid = "kid-2"
            self.active_key = self.key_rotated
            self.jwks_keys = [
                _rsa_jwk(self.key_primary, "kid-1"),
                _rsa_jwk(self.key_rotated, "kid-2"),
            ]

    def __enter__(self) -> BetterAuthV1StubServer:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


def test_betterauth_v1_end_to_end_with_opaque_access_token_and_jwks_verifier(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert OWNER != UID
    caplog.set_level(logging.DEBUG)
    with BetterAuthV1StubServer() as server:
        home = seed_bound_home(tmp_path, server.issuer, owner=OWNER, uid=UID)
        port = org_request_mailbox_factory(
            home,
            lambda: MailboxPrincipal(issuer=server.issuer, uid=UID, owner=OWNER, generation=1),
        )
        verifier = org_request_verifier_factory(home=home)

        created = port.create_mailbox(ORG_ID)
        assert isinstance(created, MailboxCreated)
        assert created.issuer == server.issuer
        assert created.created_at_ms == server.now_sec * 1000
        assert port.lookup_mailbox_for_org(ORG_ID) == created

        posted = port.post_request(
            created.mailbox_id, device_public_key=V1_NODEKEY, nonce=V1_NONCE
        )
        assert posted.status == "pending"
        assert posted.created_at_ms == server.now_sec * 1000
        assert posted.expires_at_ms == (server.now_sec + 86_400) * 1000

        post_req = next(
            row
            for row in server.received
            if row["method"] == "POST" and row["path"] == f"{V1_BASE}/request"
        )
        post_body = json.loads(post_req["raw_body"])
        assert post_body["devicePublicKey"] == V1_WIRE_DEVICE_KEY
        assert not post_body["devicePublicKey"].startswith("nodekey:")

        repeated = port.post_request(
            created.mailbox_id, device_public_key=V1_NODEKEY, nonce=V1_NONCE
        )
        assert repeated.request_id == posted.request_id
        assert repeated.status == "pending"

        listed = port.list_requests(created.mailbox_id)
        assert len(listed.items) == 1
        item = listed.items[0]
        assert item.request_id == posted.request_id
        assert item.uid == UID
        assert item.device_public_key == V1_WIRE_DEVICE_KEY
        assert item.nonce == V1_NONCE

        verified = verifier.verify_request(
            item,
            expected_issuer=server.issuer,
            expected_mailbox_id=created.mailbox_id,
            now_ms=server.now_sec * 1000,
        )
        assert verified == VerifiedMailboxRequest(
            request_id=posted.request_id,
            mailbox_id=created.mailbox_id,
            issuer=server.issuer,
            sub=UID,
            preferred_username=OWNER,
            device_public_key=V1_NODEKEY,
            iat_ms=server.now_sec * 1000,
            exp_ms=(server.now_sec + 300) * 1000,
            nonce=V1_NONCE,
            jti=f"jti-{posted.request_id}-{server.now_sec}",
        )

        pending_in_all = port.list_requests(created.mailbox_id, status="all", limit=50)
        assert len(pending_in_all.items) == 1
        assert pending_in_all.items[0].request_jwt
        replied = port.reply_request(
            created.mailbox_id,
            posted.request_id,
            decision="approved",
            reply_ciphertext=V1_REPLY_CT,
        )
        assert replied.status == "replied"
        assert replied.replied_at_ms == server.now_sec * 1000
        replied_again = port.reply_request(
            created.mailbox_id,
            posted.request_id,
            decision="approve",
            reply_ciphertext=V1_REPLY_CT,
        )
        assert replied_again == replied

        viewed = port.read_request(created.mailbox_id, posted.request_id)
        assert viewed.status == "replied"
        assert viewed.decision == "approved"
        assert viewed.reply_ciphertext == V1_REPLY_CT
        assert viewed.error_code is None
        assert viewed.reason is None
        assert viewed.created_at_ms == server.now_sec * 1000
        assert viewed.replied_at_ms == server.now_sec * 1000

        second = port.post_request(
            created.mailbox_id, device_public_key=V1_SECOND_NODEKEY, nonce=V1_NONCE
        )
        refused = port.reply_request(
            created.mailbox_id,
            second.request_id,
            decision="refuse",
            reason="member_conflict",
        )
        assert refused.status == "refused"
        assert refused.replied_at_ms == server.now_sec * 1000
        refused_view = port.read_request(created.mailbox_id, second.request_id)
        assert refused_view.status == "refused"
        assert refused_view.decision == "rejected"
        assert refused_view.reason == "member_conflict"
        assert refused_view.error_code == "member_conflict"
        assert refused_view.reply_ciphertext is None

        all_page = port.list_requests(created.mailbox_id, status="all", limit=50)
        assert len(all_page.items) == 2
        assert all(row.request_jwt is None for row in all_page.items)

        with pytest.raises(MailboxConflict) as conflict_err:
            port.reply_request(
                created.mailbox_id,
                second.request_id,
                decision="refuse",
                reason="member_conflict",
            )
        assert conflict_err.value.detail == "request-not-pending"
        assert conflict_err.value.remote_status == "refused"
        assert conflict_err.value.status_code == 409
        assert conflict_err.value.remote_error == "request_not_pending"

        closed = port.close_mailbox(created.mailbox_id)
        assert closed == MailboxClosed(mailbox_id=created.mailbox_id, closed=True)
        assert port.lookup_mailbox_for_org(ORG_ID) is None

        for cap in server.issued_capabilities:
            assert cap not in caplog.text
        for tok in server.issued_access_tokens:
            assert tok not in caplog.text


def test_betterauth_v1_error_codes_and_rate_limit_headers(tmp_path: Path) -> None:
    with BetterAuthV1StubServer() as server:
        home = seed_bound_home(tmp_path, server.issuer, owner=OWNER, uid=UID)
        port = IdentityCredentialService().create_org_request_mailbox(
            home,
            resolve_principal=lambda: MailboxPrincipal(
                issuer=server.issuer, uid=UID, owner=OWNER, generation=1
            ),
            transport=HttpTransport(),
        )

        server.force_once[f"{V1_BASE}/mailbox"] = [
            (401, {"error": "token_client_not_allowed"}, {})
        ]
        with pytest.raises(MailboxNotLoggedIn) as wrong_client:
            port.create_mailbox(ORG_ID)
        assert wrong_client.value.detail == "token-client-not-allowed"
        assert server.refresh_counter == 1

        server.force_once[f"{V1_BASE}/mailbox"] = [
            (409, {"error": "mailbox_limit_reached"}, {})
        ]
        with pytest.raises(MailboxConflict) as limit_err:
            port.create_mailbox(ORG_ID)
        assert limit_err.value.detail == "mailbox-limit-reached"

        created = port.create_mailbox(ORG_ID)

        with pytest.raises(ValueError):
            port.post_request(
                created.mailbox_id, device_public_key=V1_WIRE_DEVICE_KEY, nonce=V1_NONCE
            )
        with pytest.raises(ValueError):
            port.post_request(
                created.mailbox_id, device_public_key="nodekey:abcd", nonce=V1_NONCE
            )

        server.force_once[f"{V1_BASE}/request"] = [
            (
                429,
                {"message": "Too many requests. Please try again later."},
                {"X-Retry-After": "12"},
            )
        ]
        with pytest.raises(MailboxRateLimited) as ip_limited:
            port.post_request(
                created.mailbox_id, device_public_key=V1_NODEKEY, nonce=V1_NONCE
            )
        assert ip_limited.value.retry_after_ms == 12000

        server.force_once[f"{V1_BASE}/request"] = [
            (
                429,
                {"error": "mailbox_full", "retryAfterSeconds": 45},
                {"Retry-After": "45"},
            )
        ]
        with pytest.raises(MailboxRateLimited) as full_err:
            port.post_request(
                created.mailbox_id, device_public_key=V1_NODEKEY, nonce=V1_NONCE
            )
        assert full_err.value.detail == "mailbox-full"
        assert full_err.value.retry_after_ms == 45000

        with pytest.raises(MailboxNotFound):
            port.read_request(created.mailbox_id, "missing-req-id-0000000")

        posted = port.post_request(
            created.mailbox_id, device_public_key=V1_NODEKEY, nonce=V1_NONCE
        )
        server.force_once[f"{V1_BASE}/request/{posted.request_id}/reply"] = [
            (410, {"error": "request_expired"}, {})
        ]
        with pytest.raises(MailboxClosedError) as expired_reply:
            port.reply_request(
                created.mailbox_id,
                posted.request_id,
                decision="approve",
                reply_ciphertext=V1_REPLY_CT,
            )
        assert expired_reply.value.detail == "request-expired"
        assert expired_reply.value.status_code == 410
        assert expired_reply.value.remote_error == "request_expired"

        server.force_once[f"{V1_BASE}/mailbox/requests"] = [
            (401, {"error": "invalid_capability"}, {})
        ]
        with pytest.raises(MailboxUnauthorized):
            port.list_requests(created.mailbox_id)


def test_jwks_verifier_enforces_sub_preferred_username_rotation_expiry_and_no_redirect(
    tmp_path: Path,
) -> None:
    with BetterAuthV1StubServer() as server, RedirectTrapServer() as trap:
        home = seed_bound_home(tmp_path, server.issuer, owner=OWNER, uid=UID)
        port = org_request_mailbox_factory(
            home,
            lambda: MailboxPrincipal(issuer=server.issuer, uid=UID, owner=OWNER),
        )
        verifier = JwksMailboxRequestVerifier(transport=HttpTransport())
        created = port.create_mailbox(ORG_ID)
        posted = port.post_request(
            created.mailbox_id, device_public_key=V1_NODEKEY, nonce=V1_NONCE
        )

        item_ok = port.list_requests(created.mailbox_id).items[0]
        verified = verifier.verify_request(
            item_ok,
            expected_issuer=server.issuer,
            expected_mailbox_id=created.mailbox_id,
            now_ms=server.now_sec * 1000,
        )
        assert verified.sub == UID
        assert verified.preferred_username == OWNER
        assert verified.sub != verified.preferred_username
        assert verified.device_public_key == V1_NODEKEY

        server.rotate_key()
        item_rotated = port.list_requests(created.mailbox_id).items[0]
        rotated_verified = verifier.verify_request(
            item_rotated,
            expected_issuer=server.issuer,
            expected_mailbox_id=created.mailbox_id,
            now_ms=server.now_sec * 1000,
        )
        assert rotated_verified.request_id == posted.request_id

        with pytest.raises(MailboxVerifierUnavailable) as proof_expired:
            verifier.verify_request(
                item_ok,
                expected_issuer=server.issuer,
                expected_mailbox_id=created.mailbox_id,
                now_ms=(server.now_sec + 301) * 1000,
            )
        assert proof_expired.value.label == "proof-expired"

        with pytest.raises(MailboxRequestInvalid) as request_expired:
            verifier.verify_request(
                item_ok,
                expected_issuer=server.issuer,
                expected_mailbox_id=created.mailbox_id,
                now_ms=(server.now_sec + 86_401) * 1000,
            )
        assert request_expired.value.code == "REQUEST_EXPIRED"

        with pytest.raises(MailboxVerifierUnavailable) as future_iat:
            verifier.verify_request(
                item_ok,
                expected_issuer=server.issuer,
                expected_mailbox_id=created.mailbox_id,
                now_ms=(server.now_sec - 35) * 1000,
            )
        assert future_iat.value.label == "proof-iat-future"

        server.include_preferred_username = False
        item_missing_user = port.list_requests(created.mailbox_id).items[0]
        with pytest.raises(MailboxRequestInvalid) as missing_user:
            verifier.verify_request(
                item_missing_user,
                expected_issuer=server.issuer,
                expected_mailbox_id=created.mailbox_id,
                now_ms=server.now_sec * 1000,
            )
        assert missing_user.value.code == "INVALID_REQUEST"
        server.include_preferred_username = True

        tampered = MailboxRequestItem(
            mailbox_id=created.mailbox_id,
            request_id=posted.request_id,
            status="pending",
            request_jwt=item_ok.request_jwt,
            uid=OTHER_UID,
            device_public_key=V1_WIRE_DEVICE_KEY,
            nonce=V1_NONCE,
        )
        with pytest.raises(MailboxRequestInvalid) as uid_mismatch:
            verifier.verify_request(
                tampered,
                expected_issuer=server.issuer,
                expected_mailbox_id=created.mailbox_id,
                now_ms=server.now_sec * 1000,
            )
        assert uid_mismatch.value.code == "INVALID_REQUEST"

        wire_key_mismatch = MailboxRequestItem(
            mailbox_id=created.mailbox_id,
            request_id=posted.request_id,
            status="pending",
            request_jwt=item_ok.request_jwt,
            uid=UID,
            device_public_key=V1_SECOND_WIRE_KEY,
            nonce=V1_NONCE,
        )
        with pytest.raises(MailboxRequestInvalid) as key_mismatch:
            verifier.verify_request(
                wire_key_mismatch,
                expected_issuer=server.issuer,
                expected_mailbox_id=created.mailbox_id,
                now_ms=server.now_sec * 1000,
            )
        assert key_mismatch.value.code == "INVALID_REQUEST"

        bad_wire_key_jwt = _sign_rs256_jwt(
            server.active_key,
            {"alg": "RS256", "typ": "mobe-org-request-proof+jwt", "kid": server.active_kid},
            {
                "iss": server.issuer,
                "aud": "mobe-org-request-authority",
                "sub": UID,
                "preferred_username": OWNER,
                "requestId": posted.request_id,
                "mailboxId": created.mailbox_id,
                "devicePublicKey": V1_NODEKEY,
                "nonce": V1_NONCE,
                "jti": "jti-bad-wire-key",
                "iat": server.now_sec,
                "exp": server.now_sec + 300,
            },
        )
        with pytest.raises(MailboxRequestInvalid) as bad_wire_key:
            verifier.verify_request(
                MailboxRequestItem(
                    mailbox_id=created.mailbox_id,
                    request_id=posted.request_id,
                    status="pending",
                    request_jwt=bad_wire_key_jwt,
                    uid=UID,
                    device_public_key=V1_NODEKEY,
                    nonce=V1_NONCE,
                ),
                expected_issuer=server.issuer,
                expected_mailbox_id=created.mailbox_id,
                now_ms=server.now_sec * 1000,
            )
        assert bad_wire_key.value.code == "INVALID_REQUEST"

        bad_alg_jwt = _sign_rs256_jwt(
            server.active_key,
            {"alg": "HS256", "typ": "mobe-org-request-proof+jwt", "kid": server.active_kid},
            {
                "iss": server.issuer,
                "aud": "mobe-org-request-authority",
                "sub": UID,
                "preferred_username": OWNER,
                "requestId": posted.request_id,
                "mailboxId": created.mailbox_id,
                "devicePublicKey": V1_WIRE_DEVICE_KEY,
                "nonce": V1_NONCE,
                "jti": "jti-bad-alg",
                "iat": server.now_sec,
                "exp": server.now_sec + 300,
            },
        )
        with pytest.raises(MailboxRequestInvalid) as bad_alg:
            verifier.verify_request(
                MailboxRequestItem(
                    mailbox_id=created.mailbox_id,
                    request_id=posted.request_id,
                    status="pending",
                    request_jwt=bad_alg_jwt,
                ),
                expected_issuer=server.issuer,
                expected_mailbox_id=created.mailbox_id,
                now_ms=server.now_sec * 1000,
            )
        assert bad_alg.value.code == "INVALID_REQUEST"

        fresh_verifier = JwksMailboxRequestVerifier(transport=HttpTransport())
        server.redirect_paths = {"/api/auth/jwks"}
        server.redirect_target = f"{trap.origin}/evil-jwks"
        with pytest.raises(MailboxVerifierUnavailable):
            fresh_verifier.verify_request(
                item_ok,
                expected_issuer=server.issuer,
                expected_mailbox_id=created.mailbox_id,
                now_ms=server.now_sec * 1000,
            )
        assert trap.received == []
        assert SECRET_ERROR_BODY_MARKER not in OTHER_OWNER


def test_create_declares_its_purpose_and_the_local_list_hides_the_capability(tmp_path: Path) -> None:
    with BetterAuthV1StubServer() as server:
        home = seed_bound_home(tmp_path, server.issuer, owner=OWNER, uid=UID)
        port = org_request_mailbox_factory(
            home, lambda: MailboxPrincipal(issuer=server.issuer, uid=UID, owner=OWNER, generation=1),
        )
        assert port.local_mailboxes() == ()
        invite, public = port.create_mailbox("invite:" + ORG_ID), port.create_mailbox(ORG_ID)
        assert server.purposes == ["invite", "public"]
        rows = port.local_mailboxes()
        assert {(row.org_id, row.mailbox_id, row.created_at_ms) for row in rows} == {
            ("invite:" + ORG_ID, invite.mailbox_id, invite.created_at_ms),
            (ORG_ID, public.mailbox_id, public.created_at_ms),
        }
        assert CAP_PREFIX not in repr(rows)
        assert port.list_requests(invite.mailbox_id, limit=1).items == ()
        port.close_mailbox(invite.mailbox_id)
        assert [row.mailbox_id for row in port.local_mailboxes()] == [public.mailbox_id]

        stranger = org_request_mailbox_factory(
            home, lambda: MailboxPrincipal(issuer="https://other.example", uid=UID, owner=OWNER, generation=1),
        )
        with pytest.raises(MailboxPrincipalMismatch):
            stranger.local_mailboxes()
