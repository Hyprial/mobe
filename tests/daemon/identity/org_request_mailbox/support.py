"""Local fake BetterAuth mailbox + OIDC server and wire contract for tests."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import http.server
import json
from pathlib import Path
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

from mobe.identity import (
    HttpTransport,
    IdentityCredential,
    write_identity_credential,
)
from mobe.identity.interface import (
    MailboxClosed,
    MailboxCreated,
    MailboxHttpRequest,
    MailboxPrincipal,
    MailboxReplyReceipt,
    MailboxRequestItem,
    MailboxRequestPage,
    MailboxRequestReceipt,
    MailboxRequestView,
)

OWNER = "alice-display"
OTHER_OWNER = "bob-display"
UID = "user.feishu.aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
OTHER_UID = "user.feishu.bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
ORG_ID = "space-org-acme-001"
DEVICE_PUBLIC_KEY = "nodekey:1111111111111111111111111111111111111111111111111111111111111111"
REQUEST_NONCE = "nonce-0123456789abcdef"
SECRET_REFRESH_PREFIX = "refresh-mailbox-secret-"
SECRET_ACCESS_PREFIX = "access-mailbox-secret-"
SECRET_CAPABILITY_PREFIX = "cap-authority-secret-"
SECRET_REQUEST_JWT_TAG = "server-signed-request-jwt-secret-"
SECRET_REPLY_CIPHERTEXT = "ciphertext-secret-reply-abc"
SECRET_ERROR_BODY_MARKER = "upstream-sensitive-error-body-marker"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def make_test_jwt(
    *,
    issuer: str,
    sub: str | None,
    preferred_username: str | None,
    aud: str = "mobe",
    token_tag: str = "1",
    extra_claims: dict[str, Any] | None = None,
    sig_prefix: str = SECRET_ACCESS_PREFIX,
) -> str:
    header = _b64url(json.dumps({"alg": "none", "typ": "JWT"}).encode("utf-8"))
    claims: dict[str, Any] = {
        "iss": issuer,
        "aud": aud,
        "jti": f"{sig_prefix}{token_tag}",
    }
    if sub is not None:
        claims["sub"] = sub
    if preferred_username is not None:
        claims["preferred_username"] = preferred_username
    if extra_claims:
        claims.update(extra_claims)
    payload = _b64url(json.dumps(claims).encode("utf-8"))
    return f"{header}.{payload}.{sig_prefix}sig-{token_tag}"


def decode_test_jwt_claims(token: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("not a jwt")
    raw = parts[1] + "=" * (-len(parts[1]) % 4)
    return json.loads(base64.urlsafe_b64decode(raw.encode("ascii")).decode("utf-8"))


class FakeMailboxWireContract:
    """Test-only wire contract exercising the real HTTP transport against the fake stub."""

    def __init__(self, *, expected_aud: str = "mobe") -> None:
        self._expected_aud = expected_aud

    def build_create_mailbox(self, purpose: str) -> MailboxHttpRequest:
        return MailboxHttpRequest(method="POST", path="/_fake/mailbox/create", json_body={"purpose": purpose})

    def parse_create_mailbox(
        self, issuer: str, status: int, payload: Any
    ) -> tuple[MailboxCreated, str]:
        if status != 201 or not isinstance(payload, dict):
            raise ValueError("bad create response")
        mailbox_id = payload.get("mailboxId")
        capability = payload.get("authorityCapability")
        if not isinstance(mailbox_id, str) or not mailbox_id:
            raise ValueError("missing mailboxId")
        if not isinstance(capability, str) or not capability:
            raise ValueError("missing authorityCapability")
        created_at = payload.get("createdAtMs")
        expires = payload.get("expiresAtMs")
        return (
            MailboxCreated(
                mailbox_id=mailbox_id,
                issuer=str(payload.get("issuer") or issuer),
                created_at_ms=created_at if type(created_at) is int else None,
                expires_at_ms=expires if type(expires) is int else None,
            ),
            capability,
        )

    def build_post_request(
        self, mailbox_id: str, *, device_public_key: str, nonce: str
    ) -> MailboxHttpRequest:
        return MailboxHttpRequest(
            method="POST",
            path="/_fake/mailbox/requests",
            json_body={
                "mailboxId": mailbox_id,
                "devicePublicKey": device_public_key,
                "nonce": nonce,
            },
        )

    def parse_post_request(
        self, mailbox_id: str, status: int, payload: Any
    ) -> MailboxRequestReceipt:
        if status != 201 or not isinstance(payload, dict):
            raise ValueError("bad post response")
        return MailboxRequestReceipt(
            mailbox_id=str(payload["mailboxId"]),
            request_id=str(payload["requestId"]),
            status=str(payload["status"]),
            expires_at_ms=payload.get("expiresAtMs"),
        )

    def build_read_request(self, mailbox_id: str, request_id: str) -> MailboxHttpRequest:
        return MailboxHttpRequest(
            method="GET",
            path="/_fake/mailbox/request-read",
            query=(("mailboxId", mailbox_id), ("requestId", request_id)),
        )

    def parse_read_request(
        self, mailbox_id: str, request_id: str, status: int, payload: Any
    ) -> MailboxRequestView:
        if status != 200 or not isinstance(payload, dict):
            raise ValueError("bad read response")
        return MailboxRequestView(
            mailbox_id=str(payload["mailboxId"]),
            request_id=str(payload["requestId"]),
            status=str(payload["status"]),
            decision=payload.get("decision"),
            reply_ciphertext=payload.get("replyCiphertext"),
            error_code=payload.get("errorCode"),
            retry_after_ms=payload.get("retryAfterMs"),
            expires_at_ms=payload.get("expiresAtMs"),
        )

    def build_list_requests(
        self,
        mailbox_id: str,
        *,
        status: str = "pending",
        cursor: str | None = None,
        limit: int | None = None,
    ) -> MailboxHttpRequest:
        _ = status
        query: list[tuple[str, str]] = [("mailboxId", mailbox_id)]
        if cursor is not None:
            query.append(("cursor", cursor))
        if limit is not None:
            query.append(("limit", str(limit)))
        return MailboxHttpRequest(
            method="GET",
            path="/_fake/mailbox/authority/list",
            query=tuple(query),
        )

    def parse_list_requests(
        self, mailbox_id: str, status: int, payload: Any
    ) -> MailboxRequestPage:
        if status != 200 or not isinstance(payload, dict):
            raise ValueError("bad list response")
        raw_items = payload.get("items")
        if not isinstance(raw_items, list):
            raise ValueError("missing items")
        items = tuple(
            MailboxRequestItem(
                mailbox_id=str(item["mailboxId"]),
                request_id=str(item["requestId"]),
                status=str(item["status"]),
                request_jwt=str(item["requestJwt"]),
                created_at_ms=item.get("createdAtMs"),
                expires_at_ms=item.get("expiresAtMs"),
            )
            for item in raw_items
        )
        return MailboxRequestPage(
            mailbox_id=str(payload["mailboxId"]),
            items=items,
            next_cursor=payload.get("nextCursor"),
        )

    def build_reply_request(
        self,
        mailbox_id: str,
        request_id: str,
        *,
        decision: str,
        reply_ciphertext: str | None,
        error_code: str | None,
        retry_after_ms: int | None,
    ) -> MailboxHttpRequest:
        body: dict[str, Any] = {
            "mailboxId": mailbox_id,
            "requestId": request_id,
            "decision": decision,
        }
        if reply_ciphertext is not None:
            body["replyCiphertext"] = reply_ciphertext
        if error_code is not None:
            body["errorCode"] = error_code
        if retry_after_ms is not None:
            body["retryAfterMs"] = retry_after_ms
        return MailboxHttpRequest(
            method="POST",
            path="/_fake/mailbox/authority/reply",
            json_body=body,
        )

    def parse_reply_request(
        self, mailbox_id: str, request_id: str, status: int, payload: Any
    ) -> MailboxReplyReceipt:
        if status != 200 or not isinstance(payload, dict):
            raise ValueError("bad reply response")
        return MailboxReplyReceipt(
            mailbox_id=str(payload["mailboxId"]),
            request_id=str(payload["requestId"]),
            status=str(payload["status"]),
        )

    def build_close_mailbox(self, mailbox_id: str) -> MailboxHttpRequest:
        return MailboxHttpRequest(
            method="POST",
            path="/_fake/mailbox/authority/close",
            json_body={"mailboxId": mailbox_id},
        )

    def parse_close_mailbox(
        self, mailbox_id: str, status: int, payload: Any
    ) -> MailboxClosed:
        if status != 200 or not isinstance(payload, dict):
            raise ValueError("bad close response")
        return MailboxClosed(
            mailbox_id=str(payload["mailboxId"]),
            closed=bool(payload.get("closed", True)),
        )

    def authority_auth_header(self, capability: str) -> tuple[str, str]:
        return ("X-Mailbox-Authority-Capability", capability)

    def verify_access_token_claims(
        self,
        access_token: str,
        *,
        expected_issuer: str,
        expected_uid: str,
        expected_owner: str,
    ) -> None:
        claims = decode_test_jwt_claims(access_token)
        if claims.get("iss") != expected_issuer:
            raise ValueError("issuer-claim-mismatch")
        if claims.get("aud") != self._expected_aud:
            raise ValueError("audience-claim-mismatch")
        sub = claims.get("sub")
        preferred_username = claims.get("preferred_username")
        if not isinstance(sub, str) or sub != expected_uid:
            raise ValueError("uid-claim-mismatch")
        if (
            not isinstance(preferred_username, str)
            or preferred_username != expected_owner
        ):
            raise ValueError("preferred-username-claim-mismatch")


_ANSWER_GATE_LIMIT_SECONDS = 60.0


@dataclass
class MailboxAnswerGate:
    """Order an answer after something the test does, instead of after a delay.

    The gate waits at most ``_ANSWER_GATE_LIMIT_SECONDS``: a deadman, so an
    abandoned test cannot park a handler for ever.

    #1975: the sign-in identity race used to be arranged by a 0.05s mutator and
    a 0.25s answer delay, so a busy machine could answer before the change.  The
    server now says the request has arrived and holds its answer until the test
    releases it, which makes "the change lands before the answer" an order of
    events rather than a race between two durations.
    """

    received: threading.Event = field(default_factory=threading.Event)
    answer: threading.Event = field(default_factory=threading.Event)

    def hold(self) -> None:
        self.received.set()
        self.answer.wait(_ANSWER_GATE_LIMIT_SECONDS)


@dataclass
class FakeMailboxState:
    active_refresh: str = f"{SECRET_REFRESH_PREFIX}0"
    refresh_counter: int = 0
    access_expires_in: int = 300
    token_sub: str | None = UID
    token_preferred_username: str | None = OWNER
    token_aud: str = "mobe"
    token_status_override: int | None = None
    redirect_target: str | None = None
    redirect_paths: set[str] = field(default_factory=set)
    force_status: dict[str, tuple[int, dict[str, Any]]] = field(default_factory=dict)
    force_once_status: dict[str, list[tuple[int, dict[str, Any]]]] = field(
        default_factory=dict
    )
    delay_seconds: dict[str, float] = field(default_factory=dict)
    answer_gates: dict[str, MailboxAnswerGate] = field(default_factory=dict)
    override_read_request_id: str | None = None
    override_read_mailbox_id: str | None = None
    override_list_mailbox_id: str | None = None
    override_create_mailbox_id: str | None = None
    mailboxes: dict[str, dict[str, Any]] = field(default_factory=dict)
    requests: dict[str, dict[str, Any]] = field(default_factory=dict)
    issued_tokens: list[str] = field(default_factory=list)
    issued_request_jwts: list[str] = field(default_factory=list)
    issued_capabilities: list[str] = field(default_factory=list)
    received: list[dict[str, Any]] = field(default_factory=list)


class RedirectTrapServer:
    """Second origin that must never receive any HTTP hop when redirects are refused."""

    def __init__(self) -> None:
        self.received: list[dict[str, Any]] = []
        trap = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _handle(self) -> None:
                trap.received.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "headers": dict(self.headers.items()),
                    }
                )
                body = json.dumps({"trap": True}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = _handle
            do_POST = _handle

            def log_message(self, _format: str, *_args: Any) -> None:
                return None

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> RedirectTrapServer:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


class FakeBetterAuthMailboxServer:
    """Real loopback HTTP server implementing OIDC refresh + fake mailbox routes."""

    def __init__(self) -> None:
        self.state = FakeMailboxState()
        self._lock = threading.Lock()
        self._mailbox_seq = 0
        self._request_seq = 0
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _send_json(
                self, status: int, body: Any, headers: dict[str, str] | None = None
            ) -> None:
                raw = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(raw)

            def _read_body(self) -> bytes:
                length = int(self.headers.get("Content-Length") or "0")
                return self.rfile.read(length) if length > 0 else b""

            def _handle(self) -> None:
                parsed = urlsplit(self.path)
                path = parsed.path
                query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
                raw_body = self._read_body()
                headers = {k.lower(): v for k, v in self.headers.items()}
                with outer._lock:
                    outer.state.received.append(
                        {
                            "method": self.command,
                            "path": path,
                            "query": query,
                            "headers": headers,
                            "raw_body": raw_body.decode("utf-8", "replace"),
                        }
                    )
                    delay = outer.state.delay_seconds.get(path, 0.0)
                    gate = outer.state.answer_gates.get(path)
                if gate is not None:
                    gate.hold()
                if delay > 0:
                    time.sleep(delay)

                with outer._lock:
                    if path in outer.state.redirect_paths and outer.state.redirect_target:
                        self.send_response(302)
                        self.send_header("Location", outer.state.redirect_target)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    once = outer.state.force_once_status.get(path)
                    if once:
                        status, payload = once.pop(0)
                        self._send_json(status, payload)
                        return
                    if path in outer.state.force_status:
                        status, payload = outer.state.force_status[path]
                        self._send_json(status, payload)
                        return

                if path == "/.well-known/openid-configuration":
                    self._send_json(
                        200,
                        {
                            "issuer": outer.issuer,
                            "device_authorization_endpoint": f"{outer.issuer}/oidc/device",
                            "token_endpoint": f"{outer.issuer}/oidc/token",
                            "userinfo_endpoint": f"{outer.issuer}/oidc/userinfo",
                        },
                    )
                    return
                if path == "/oidc/token":
                    self._handle_token(raw_body)
                    return
                if path == "/_fake/mailbox/create":
                    self._handle_create(headers)
                    return
                if path == "/_fake/mailbox/requests":
                    self._handle_post(headers, raw_body)
                    return
                if path == "/_fake/mailbox/request-read":
                    self._handle_read(headers, query)
                    return
                if path == "/_fake/mailbox/authority/list":
                    self._handle_list(headers, query)
                    return
                if path == "/_fake/mailbox/authority/reply":
                    self._handle_reply(headers, raw_body)
                    return
                if path == "/_fake/mailbox/authority/close":
                    self._handle_close(headers, raw_body)
                    return
                self._send_json(404, {"error": SECRET_ERROR_BODY_MARKER})

            def _handle_token(self, raw_body: bytes) -> None:
                form = {
                    k: v[0]
                    for k, v in parse_qs(raw_body.decode("utf-8", "replace")).items()
                }
                with outer._lock:
                    if outer.state.token_status_override is not None:
                        self._send_json(
                            outer.state.token_status_override,
                            {
                                "error": "server_error",
                                "error_description": SECRET_ERROR_BODY_MARKER,
                            },
                        )
                        return
                    if form.get("refresh_token") != outer.state.active_refresh:
                        self._send_json(
                            400,
                            {
                                "error": "invalid_grant",
                                "error_description": SECRET_ERROR_BODY_MARKER,
                            },
                        )
                        return
                    outer.state.refresh_counter += 1
                    tag = str(outer.state.refresh_counter)
                    rotated = f"{SECRET_REFRESH_PREFIX}{tag}"
                    outer.state.active_refresh = rotated
                    access = make_test_jwt(
                        issuer=outer.issuer,
                        sub=outer.state.token_sub,
                        preferred_username=outer.state.token_preferred_username,
                        aud=outer.state.token_aud,
                        token_tag=tag,
                    )
                    outer.state.issued_tokens.extend([rotated, access])
                    self._send_json(
                        200,
                        {
                            "access_token": access,
                            "refresh_token": rotated,
                            "token_type": "Bearer",
                            "expires_in": outer.state.access_expires_in,
                        },
                    )

            def _require_bearer(self, headers: dict[str, str]) -> dict[str, Any] | None:
                auth = headers.get("authorization", "")
                if not auth.startswith("Bearer "):
                    self._send_json(401, {"error": SECRET_ERROR_BODY_MARKER})
                    return None
                token = auth.removeprefix("Bearer ")
                with outer._lock:
                    if token not in outer.state.issued_tokens:
                        self._send_json(401, {"error": SECRET_ERROR_BODY_MARKER})
                        return None
                return decode_test_jwt_claims(token)

            def _require_capability(
                self, headers: dict[str, str], mailbox_id: str
            ) -> dict[str, Any] | None:
                cap = headers.get("x-mailbox-authority-capability")
                with outer._lock:
                    box = outer.state.mailboxes.get(mailbox_id)
                    if box is None:
                        self._send_json(404, {"error": SECRET_ERROR_BODY_MARKER})
                        return None
                    if not cap or cap != box["capability"]:
                        self._send_json(403, {"error": SECRET_ERROR_BODY_MARKER})
                        return None
                    return box

            def _handle_create(self, headers: dict[str, str]) -> None:
                claims = self._require_bearer(headers)
                if claims is None:
                    return
                with outer._lock:
                    outer._mailbox_seq += 1
                    mailbox_id = (
                        outer.state.override_create_mailbox_id
                        or f"mbx-{outer._mailbox_seq}"
                    )
                    capability = f"{SECRET_CAPABILITY_PREFIX}{outer._mailbox_seq}"
                    outer.state.issued_capabilities.append(capability)
                    outer.state.mailboxes[mailbox_id] = {
                        "mailboxId": mailbox_id,
                        "capability": capability,
                        "closed": False,
                        "ownerSub": claims["sub"],
                    }
                self._send_json(
                    201,
                    {
                        "mailboxId": mailbox_id,
                        "issuer": outer.issuer,
                        "authorityCapability": capability,
                        "createdAtMs": 1800000000000,
                        "expiresAtMs": 1900000000000,
                    },
                )

            def _handle_post(self, headers: dict[str, str], raw_body: bytes) -> None:
                claims = self._require_bearer(headers)
                if claims is None:
                    return
                body = json.loads(raw_body.decode("utf-8"))
                mailbox_id = body["mailboxId"]
                device_public_key = body["devicePublicKey"]
                nonce = body["nonce"]
                with outer._lock:
                    box = outer.state.mailboxes.get(mailbox_id)
                    if box is None:
                        self._send_json(404, {"error": SECRET_ERROR_BODY_MARKER})
                        return
                    if box["closed"]:
                        self._send_json(410, {"error": SECRET_ERROR_BODY_MARKER})
                        return
                    outer._request_seq += 1
                    req_id = f"req-{outer._request_seq}"
                    signed_jwt = make_test_jwt(
                        issuer=outer.issuer,
                        sub=claims["sub"],
                        preferred_username=claims["preferred_username"],
                        aud="mobe-org-request",
                        token_tag=req_id,
                        extra_claims={
                            "mailboxId": mailbox_id,
                            "requestId": req_id,
                            "devicePublicKey": device_public_key,
                            "nonce": nonce,
                        },
                        sig_prefix=SECRET_REQUEST_JWT_TAG,
                    )
                    outer.state.issued_request_jwts.append(signed_jwt)
                    outer.state.requests[req_id] = {
                        "mailboxId": mailbox_id,
                        "requestId": req_id,
                        "status": "pending",
                        "requesterUid": claims["sub"],
                        "requestJwt": signed_jwt,
                        "decision": None,
                        "replyCiphertext": None,
                        "errorCode": None,
                        "retryAfterMs": None,
                        "createdAtMs": 1800000000000,
                        "expiresAtMs": 1800003600000,
                    }
                self._send_json(
                    201,
                    {
                        "mailboxId": mailbox_id,
                        "requestId": req_id,
                        "status": "pending",
                        "expiresAtMs": 1800003600000,
                    },
                )

            def _handle_read(
                self, headers: dict[str, str], query: dict[str, str]
            ) -> None:
                claims = self._require_bearer(headers)
                if claims is None:
                    return
                mailbox_id = query.get("mailboxId", "")
                request_id = query.get("requestId", "")
                with outer._lock:
                    row = outer.state.requests.get(request_id)
                    if row is None or row["mailboxId"] != mailbox_id:
                        self._send_json(404, {"error": SECRET_ERROR_BODY_MARKER})
                        return
                    if row["requesterUid"] != claims["sub"]:
                        self._send_json(403, {"error": SECRET_ERROR_BODY_MARKER})
                        return
                    response = {
                        "mailboxId": outer.state.override_read_mailbox_id or row["mailboxId"],
                        "requestId": outer.state.override_read_request_id or row["requestId"],
                        "status": row["status"],
                        "decision": row["decision"],
                        "replyCiphertext": row["replyCiphertext"],
                        "errorCode": row["errorCode"],
                        "retryAfterMs": row["retryAfterMs"],
                        "expiresAtMs": row["expiresAtMs"],
                    }
                self._send_json(200, response)

            def _handle_list(
                self, headers: dict[str, str], query: dict[str, str]
            ) -> None:
                mailbox_id = query.get("mailboxId", "")
                if self._require_capability(headers, mailbox_id) is None:
                    return
                with outer._lock:
                    items = [
                        dict(row)
                        for row in outer.state.requests.values()
                        if row["mailboxId"] == mailbox_id
                    ]
                    out_id = outer.state.override_list_mailbox_id or mailbox_id
                self._send_json(
                    200,
                    {"mailboxId": out_id, "items": items, "nextCursor": None},
                )

            def _handle_reply(self, headers: dict[str, str], raw_body: bytes) -> None:
                body = json.loads(raw_body.decode("utf-8"))
                mailbox_id = body["mailboxId"]
                request_id = body["requestId"]
                box = self._require_capability(headers, mailbox_id)
                if box is None:
                    return
                if box["closed"]:
                    self._send_json(410, {"error": SECRET_ERROR_BODY_MARKER})
                    return
                with outer._lock:
                    row = outer.state.requests.get(request_id)
                    if row is None or row["mailboxId"] != mailbox_id:
                        self._send_json(404, {"error": SECRET_ERROR_BODY_MARKER})
                        return
                    if row["status"] == "replied":
                        self._send_json(409, {"error": SECRET_ERROR_BODY_MARKER})
                        return
                    row["status"] = "replied"
                    row["decision"] = body["decision"]
                    row["replyCiphertext"] = body.get("replyCiphertext")
                    row["errorCode"] = body.get("errorCode")
                    row["retryAfterMs"] = body.get("retryAfterMs")
                self._send_json(
                    200,
                    {
                        "mailboxId": mailbox_id,
                        "requestId": request_id,
                        "status": "replied",
                    },
                )

            def _handle_close(self, headers: dict[str, str], raw_body: bytes) -> None:
                body = json.loads(raw_body.decode("utf-8"))
                mailbox_id = body["mailboxId"]
                box = self._require_capability(headers, mailbox_id)
                if box is None:
                    return
                with outer._lock:
                    box["closed"] = True
                self._send_json(200, {"mailboxId": mailbox_id, "closed": True})

            do_GET = _handle
            do_POST = _handle

            def log_message(self, _format: str, *_args: Any) -> None:
                return None

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.issuer = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def secrets(self) -> list[str]:
        return [
            self.state.active_refresh,
            *self.state.issued_tokens,
            *self.state.issued_request_jwts,
            *self.state.issued_capabilities,
            SECRET_REPLY_CIPHERTEXT,
            SECRET_ERROR_BODY_MARKER,
        ]

    def __enter__(self) -> FakeBetterAuthMailboxServer:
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
            obtained_at="2026-12-09T00:00:00+00:00",
            identity_generation=generation,
        ),
        home / "secrets" / "login.json",
    )
    return home


def make_mailbox_port(
    home: Path,
    *,
    issuer: str,
    uid: str = UID,
    owner: str = OWNER,
    generation: int | None = None,
    transport: HttpTransport | None = None,
    wire_contract: FakeMailboxWireContract | None = None,
):
    from mobe.identity import IdentityCredentialService

    return IdentityCredentialService().create_org_request_mailbox(
        home,
        resolve_principal=lambda: MailboxPrincipal(
            issuer=issuer, uid=uid, owner=owner, generation=generation
        ),
        transport=transport or HttpTransport(),
        wire_contract=wire_contract or FakeMailboxWireContract(),
    )
