"""Isolated synthetic fixtures for issuer daemon-proxy tests."""

from __future__ import annotations

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
from pathlib import Path
import socket
import threading
import urllib.parse
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from mobe.identity import IdentityCredential, write_identity_credential
from mobe.kernel import secure_private_directory

LOOPBACK_V4 = str(ipaddress.IPv4Address(0x7F000001))
REMOTE_ISSUER_HOST = "issuer.example"
REMOTE_ISSUER = f"http://{REMOTE_ISSUER_HOST}"
REMOTE_ISSUER_ALT = "http://issuer-two.example"
OWNER = "alice-display"
UID = "00000000-0000-4000-8000-000000000001"
ORG_ID = "space-org-example-001"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _int_b64(value: int) -> str:
    length = max(1, (value.bit_length() + 7) // 8)
    return _b64url(value.to_bytes(length, "big"))


def unused_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((LOOPBACK_V4, 0))
        return int(sock.getsockname()[1])


def make_private_home(root: Path, name: str = "home") -> Path:
    return secure_private_directory(root / name, create=True, mode=0o700)


def seed_bound_oidc_home(
    home: Path,
    issuer: str,
    *,
    owner: str = OWNER,
    uid: str = UID,
    generation: int = 1,
    refresh_token: str = "synthetic-refresh-0",
) -> Path:
    secure_private_directory(home, create=True, mode=0o700)
    settings = {
        "version": 1,
        "owner": owner,
        "identityMode": "oidc",
        "identityIssuer": issuer,
        "userId": uid,
        "username": owner,
        "homeAccount": {"issuer": issuer, "userId": uid, "owner": owner},
    }
    (home / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    write_identity_credential(
        IdentityCredential(
            version=1,
            issuer=issuer,
            refresh_token=refresh_token,
            obtained_at="2026-12-12T00:00:00+00:00",
            identity_generation=generation,
        ),
        home / "secrets" / "login.json",
    )
    return home


class RecordingHttpProxy:
    """Synthetic HTTP proxy that forwards requests to an in-memory responder."""

    def __init__(
        self,
        responder: Any,
        *,
        name: str = "proxy",
        drop_paths: set[str] | None = None,
    ) -> None:
        self.name = name
        self._responder = responder
        self.drop_paths = set(drop_paths or ())
        self.requests: list[tuple[str, str]] = []
        self._lock = threading.Lock()
        proxy = self

        class _Handler(BaseHTTPRequestHandler):
            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length > 0 else b""
                with proxy._lock:
                    proxy.requests.append((self.command, self.path))
                    should_drop = any(
                        urllib.parse.urlsplit(self.path).path == p
                        for p in proxy.drop_paths
                    )
                if should_drop:
                    self.connection.close()
                    return
                status, headers, payload = proxy._responder(
                    self.command, self.path, dict(self.headers.items()), body
                )
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                if payload:
                    self.wfile.write(payload)

            do_GET = _handle
            do_POST = _handle

            def log_message(self, *_args: object) -> None:
                return None

        self._server = ThreadingHTTPServer((LOOPBACK_V4, 0), _Handler)
        port = int(self._server.server_address[1])
        self.url = f"http://{LOOPBACK_V4}:{port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> RecordingHttpProxy:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


class SyntheticIssuerResponder:
    """In-memory OIDC + JWKS + mailbox HTTP responder for proxy routing tests."""

    def __init__(self, issuer: str = REMOTE_ISSUER) -> None:
        self.issuer = issuer
        self.redirect_paths: dict[str, str] = {}
        self.token_poll_outcomes: list[tuple[int, dict[str, Any]]] = []
        self.token_posts = 0
        self.refresh_posts = 0
        self.mailbox_posts = 0
        self.jwks_hits = 0
        self.redirect_target_hits = 0
        self._key_version = 1
        self._keys: dict[str, rsa.RSAPrivateKey] = {
            "kid-1": rsa.generate_private_key(public_exponent=65537, key_size=2048),
            "kid-2": rsa.generate_private_key(public_exponent=65537, key_size=2048),
        }
        self.active_kids: list[str] = ["kid-1"]

    def sign_proof(
        self,
        *,
        kid: str,
        claims: dict[str, Any],
    ) -> str:
        header = _b64url(
            json.dumps(
                {"alg": "RS256", "kid": kid, "typ": "mobe-org-request-proof+jwt"},
                separators=(",", ":"),
            ).encode("utf-8")
        )
        body = _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
        signing_input = f"{header}.{body}".encode("ascii")
        sig = self._keys[kid].sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
        return f"{header}.{body}.{_b64url(sig)}"

    def _jwks_document(self) -> dict[str, Any]:
        entries = []
        for kid in self.active_kids:
            pub = self._keys[kid].public_key().public_numbers()
            entries.append(
                {
                    "kty": "RSA",
                    "alg": "RS256",
                    "use": "sig",
                    "kid": kid,
                    "n": _int_b64(pub.n),
                    "e": _int_b64(pub.e),
                }
            )
        return {"keys": entries}

    def _json_reply(
        self, status: int, body: dict[str, Any]
    ) -> tuple[int, dict[str, str], bytes]:
        return status, {"Content-Type": "application/json"}, json.dumps(body).encode("utf-8")

    def __call__(
        self,
        method: str,
        raw_url: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, str], bytes]:
        parsed = urllib.parse.urlsplit(raw_url)
        path = parsed.path
        if path == "/redirect-landed":
            self.redirect_target_hits += 1
            return self._json_reply(200, {"landed": True})
        if path in self.redirect_paths:
            return 302, {"Location": self.redirect_paths[path]}, b""
        if path == "/.well-known/openid-configuration":
            return self._json_reply(
                200,
                {
                    "issuer": self.issuer,
                    "device_authorization_endpoint": f"{self.issuer}/api/device",
                    "token_endpoint": f"{self.issuer}/api/token",
                    "userinfo_endpoint": f"{self.issuer}/api/userinfo",
                    "jwks_uri": f"{self.issuer}/api/jwks",
                    "revocation_endpoint": f"{self.issuer}/api/revoke",
                },
            )
        if path == "/api/jwks":
            self.jwks_hits += 1
            return self._json_reply(200, self._jwks_document())
        if path == "/api/device":
            return self._json_reply(
                200,
                {
                    "device_code": "synthetic-device-code",
                    "user_code": "SYNTH-0001",
                    "verification_uri": f"{self.issuer}/verify",
                    "expires_in": 300,
                    "interval": 1,
                },
            )
        if path == "/api/token":
            form = urllib.parse.parse_qs(body.decode("utf-8"))
            grant = (form.get("grant_type") or [""])[0]
            if grant == "refresh_token":
                self.refresh_posts += 1
                return self._json_reply(
                    200,
                    {
                        "access_token": f"synthetic-access-{self.refresh_posts}",
                        "refresh_token": f"synthetic-refresh-{self.refresh_posts}",
                        "expires_in": 300,
                    },
                )
            self.token_posts += 1
            if self.token_poll_outcomes:
                status, doc = self.token_poll_outcomes.pop(0)
                return self._json_reply(status, doc)
            return self._json_reply(
                200,
                {
                    "access_token": f"synthetic-login-access-{self.token_posts}",
                    "refresh_token": f"synthetic-login-refresh-{self.token_posts}",
                },
            )
        if path == "/api/userinfo":
            return self._json_reply(
                200,
                {"sub": UID, "preferred_username": OWNER},
            )
        if path == "/api/revoke":
            return self._json_reply(200, {})
        if path == "/_fake/mailbox/create":
            self.mailbox_posts += 1
            return self._json_reply(
                201,
                {
                    "mailboxId": f"mbox-00000000000000000{self.mailbox_posts}",
                    "issuer": self.issuer,
                    "authorityCapability": f"synthetic-cap-{self.mailbox_posts}",
                    "createdAt": 1765290000000,
                    "expiresAt": 1765376400000,
                },
            )
        if path == "/_fake/mailbox/ping":
            self.mailbox_posts += 1
            return self._json_reply(200, {"ok": True, "count": self.mailbox_posts})
        return self._json_reply(404, {"error": "not_found"})


def patch_no_system_proxy_and_remote_dns(monkeypatch: Any) -> None:
    from mobe.kernel import manysys

    monkeypatch.setattr(manysys, "system_proxy_settings", lambda: {})
    real_getaddrinfo = socket.getaddrinfo

    def _resolver(host: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(host, str) and host.endswith(".example"):
            raise socket.gaierror("synthetic remote host")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", _resolver)
