"""A stand-in for the sign-in service, only for the group member scenario on machines that may not hold the real one.

It answers the routes that ``run-group-members.py`` uses, from memory, over HTTPS on 127.0.0.1. It is written from this
repository's client code and contracts. A run against it does NOT show that the real sign-in service works.

Really checked:

* passwords, the session cookie and the ``Origin`` header of the browser routes;
* device codes: client id, pending, approved, expired and single use;
* access tokens (opaque, expiring) and refresh tokens (rotated, single use);
* user keys: the Ed25519 signature over the challenge, one use per challenge, and whose challenge and lookup it is;
* RS256 signatures on bindings, revocation statements and request proofs, published at the JWKS route;
* who created an organization, who may read or change its row, and that a join address names that row and issuer;
* mailboxes: the capability, closed mailboxes, the requester of a request and one reply per request.

Simplified: two fixed accounts and no sign-up, mail, password reset, rate limit, persistence, key revocation, token
revocation or mailbox idle expiry; any signed-in account may add itself to a group organization; a device code can be
looked up without a session; the lifetime an invitation address states is not enforced; request and mailbox lifetimes
and every unspecified limit are this file's own choice. Any of these can hide a problem that the real service shows.

The log holds the method, the route template and the status. It never holds a path value, a query, a header or a body.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import ipaddress
import json
import re
import secrets
import ssl
import sys
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CLIENT_ID = "mobe"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
DEVICE_SECONDS = 600
ACCESS_SECONDS = 900
CHALLENGE_SECONDS = 300
MAX_BODY = 65536
SESSION_COOKIE = "standin.session"
USER_KEY = "/api/auth/mobe/user-key"


class Reject(Exception):
    """One refused request: the status and the public error body."""

    def __init__(self, status: int, error: str, /, **extra: Any) -> None:
        super().__init__(error)
        self.status = status
        self.body = {"error": error, **extra}


@dataclass(frozen=True)
class Account:
    uid: str
    email: str
    password: str
    username: str


@dataclass(frozen=True)
class Request:
    params: tuple[str, ...]
    query: dict[str, str]
    headers: Any
    body: bytes

    def json(self) -> dict[str, Any]:
        try:
            value = json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise Reject(400, "invalid_request") from None
        if not isinstance(value, dict):
            raise Reject(400, "invalid_request")
        return value

    def fields(self, *names: str) -> list[str]:
        value = self.json()
        if set(value) != set(names) or not all(isinstance(value[name], str) and value[name] for name in names):
            raise Reject(400, "invalid_request")
        return [value[name] for name in names]

    def form(self) -> dict[str, str]:
        try:
            return {name: values[0] for name, values in parse_qs(self.body.decode("utf-8")).items()}
        except UnicodeDecodeError:
            raise Reject(400, "invalid_request") from None

    def bearer(self) -> str:
        scheme, _, value = (self.headers.get("Authorization") or "").partition(" ")
        return value if scheme == "Bearer" else ""


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def printable(value: str, limit: int = 128) -> str:
    if len(value) > limit or not value.isprintable():
        raise Reject(400, "invalid_request")
    return value


class Issuer:
    """Accounts, sessions, tokens, signing and the sign-in routes. Other route groups register on it."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self.origin = ""
        self.lock = threading.Lock()
        self.accounts = tuple(
            Account(str(uuid.uuid4()), f"tester-{index}@example.com", secrets.token_urlsafe(24),
                    f"standin-{secrets.token_hex(4)}")
            for index in (1, 2)
        )
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = secrets.token_hex(8)
        self.sessions: dict[str, Account] = {}
        self.devices: dict[str, dict[str, Any]] = {}
        self.access: dict[str, tuple[Account, float]] = {}
        self.refresh: dict[str, Account] = {}
        self.challenges: dict[str, dict[str, Any]] = {}
        self.bindings: dict[tuple[str, str], str] = {}
        self.routes: list[tuple[str, re.Pattern[str], str, Callable[[Request], tuple]]] = []
        for method, template, handler in (
            ("GET", "/healthz", self.health),
            ("GET", "/.well-known/openid-configuration", self.discovery),
            ("GET", "/api/auth/jwks", self.jwks),
            ("POST", "/api/auth/sign-in/email", self.sign_in),
            ("GET", "/api/auth/get-session", self.get_session),
            ("POST", "/api/auth/device/code", self.device_code),
            ("GET", "/api/auth/device", self.device_lookup),
            ("POST", "/api/auth/device/approve", self.device_approve),
            ("POST", "/api/auth/oauth2/token", self.token),
            ("GET", "/api/auth/oauth2/userinfo", self.userinfo),
            ("POST", f"{USER_KEY}/challenge", self.user_key_challenge),
            ("POST", f"{USER_KEY}/bind", self.user_key_bind),
            ("POST", f"{USER_KEY}/lookup", self.user_key_lookup),
        ):
            self.route(method, template, handler)

    def route(self, method: str, template: str, handler: Callable[[Request], tuple]) -> None:
        pattern = re.compile(re.sub(r"\\\{[a-z]+\\\}", "([A-Za-z0-9_-]+)", re.escape(template)))
        self.routes.append((method, pattern, template, handler))

    def answer(self, method: str, target: str, headers: Any, body: bytes) -> tuple[str, int, dict, dict]:
        parts = urlsplit(target)
        for verb, pattern, template, handler in self.routes:
            found = pattern.fullmatch(parts.path)
            if verb != method or found is None:
                continue
            query = {name: values[0] for name, values in parse_qs(parts.query).items()}
            try:
                with self.lock:
                    status, value, *extra = handler(Request(found.groups(), query, headers, body))
            except Reject as refused:
                return template, refused.status, refused.body, {}
            except Exception as error:
                return f"{template} {type(error).__name__}", 500, {"error": "server_error"}, {}
            return template, status, value, extra[0] if extra else {}
        return "<unmatched>", 404, {"error": "not_found"}, {}

    def sign(self, typ: str, claims: dict[str, Any]) -> str:
        head = {"alg": "RS256", "kid": self.kid, "typ": typ}
        text = ".".join(b64url(json.dumps(part, separators=(",", ":")).encode()) for part in (head, claims))
        return f"{text}.{b64url(self.key.sign(text.encode('ascii'), padding.PKCS1v15(), hashes.SHA256()))}"

    def account_for(self, request: Request) -> Account:
        found = self.access.get(request.bearer())
        if found is None or found[1] <= self.clock():
            raise Reject(401, "invalid_token")
        return found[0]

    def health(self, request: Request) -> tuple:
        return 200, {"status": "ok", "environment": "signin-stand-in"}

    def discovery(self, request: Request) -> tuple:
        return 200, {
            "issuer": self.origin,
            "device_authorization_endpoint": f"{self.origin}/api/auth/device/code",
            "token_endpoint": f"{self.origin}/api/auth/oauth2/token",
            "userinfo_endpoint": f"{self.origin}/api/auth/oauth2/userinfo",
            "jwks_uri": f"{self.origin}/api/auth/jwks",
        }

    def jwks(self, request: Request) -> tuple:
        numbers = self.key.public_key().public_numbers()
        encoded = {name: b64url(value.to_bytes((value.bit_length() + 7) // 8, "big"))
                   for name, value in (("n", numbers.n), ("e", numbers.e))}
        return 200, {"keys": [{"kty": "RSA", "alg": "RS256", "use": "sig", "kid": self.kid, **encoded}]}

    def same_origin(self, request: Request) -> None:
        if request.headers.get("Origin") != self.origin:
            raise Reject(403, "invalid_origin")

    def session(self, request: Request) -> Account:
        try:
            morsel = SimpleCookie(request.headers.get("Cookie") or "").get(SESSION_COOKIE)
        except CookieError:
            morsel = None
        account = None if morsel is None else self.sessions.get(morsel.value)
        if account is None:
            raise Reject(401, "unauthorized")
        return account

    def sign_in(self, request: Request) -> tuple:
        self.same_origin(request)
        email, password = request.fields("email", "password")
        for account in self.accounts:
            if account.email == email and secrets.compare_digest(account.password.encode(), password.encode()):
                value = secrets.token_urlsafe(32)
                self.sessions[value] = account
                cookie = f"{SESSION_COOKIE}={value}; Path=/; Secure; HttpOnly; SameSite=Lax"
                return 200, {"redirect": False, "user": self.user(account)}, {"Set-Cookie": cookie}
        return 401, {"code": "INVALID_EMAIL_OR_PASSWORD"}

    @staticmethod
    def user(account: Account) -> dict[str, Any]:
        return {"id": account.uid, "email": account.email, "emailVerified": True, "name": account.username}

    def get_session(self, request: Request) -> tuple:
        return 200, {"user": self.user(self.session(request)), "session": {}}

    def device_code(self, request: Request) -> tuple:
        if request.form().get("client_id") != CLIENT_ID:
            raise Reject(400, "invalid_client")
        device = secrets.token_urlsafe(32)
        user_code = "".join(secrets.choice("BCDFGHJKLMNPQRSTVWXZ") for _ in range(8))
        self.devices[device] = {"userCode": user_code, "account": None, "expires": self.clock() + DEVICE_SECONDS}
        return 200, {
            "device_code": device, "user_code": user_code, "verification_uri": f"{self.origin}/device",
            "verification_uri_complete": f"{self.origin}/device?user_code={user_code}",
            "expires_in": DEVICE_SECONDS, "interval": 1,
        }

    def pending_device(self, user_code: object) -> dict[str, Any]:
        for entry in self.devices.values():
            if entry["userCode"] == user_code and entry["expires"] > self.clock():
                return entry
        raise Reject(400, "invalid_request")

    def device_lookup(self, request: Request) -> tuple:
        entry = self.pending_device(request.query.get("user_code"))
        return 200, {"user_code": entry["userCode"], "status": "pending" if entry["account"] is None else "approved"}

    def device_approve(self, request: Request) -> tuple:
        self.same_origin(request)
        account = self.session(request)
        entry = self.pending_device(request.fields("userCode")[0])
        if entry["account"] is not None:
            raise Reject(400, "invalid_request")
        entry["account"] = account
        return 200, {"success": True}

    def token(self, request: Request) -> tuple:
        form = request.form()
        if form.get("client_id") != CLIENT_ID:
            raise Reject(400, "invalid_client")
        if form.get("grant_type") == DEVICE_GRANT:
            code = form.get("device_code", "")
            entry = self.devices.get(code)
            if entry is None:
                raise Reject(400, "invalid_grant")
            if entry["expires"] <= self.clock():
                raise Reject(400, "expired_token")
            if entry["account"] is None:
                raise Reject(400, "authorization_pending")
            del self.devices[code]
            return self.issue(entry["account"])
        if form.get("grant_type") == "refresh_token":
            account = self.refresh.pop(form.get("refresh_token", ""), None)
            if account is None:
                raise Reject(400, "invalid_grant")
            return self.issue(account)
        raise Reject(400, "unsupported_grant_type")

    def issue(self, account: Account) -> tuple:
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.access[access] = (account, self.clock() + ACCESS_SECONDS)
        self.refresh[refresh] = account
        return 200, {"access_token": access, "refresh_token": refresh, "token_type": "Bearer",
                     "expires_in": ACCESS_SECONDS}

    def userinfo(self, request: Request) -> tuple:
        account = self.account_for(request)
        return 200, {"sub": account.uid, "preferred_username": account.username, "name": account.username,
                     "email": account.email, "email_verified": True}

    def user_key_challenge(self, request: Request) -> tuple:
        account = self.account_for(request)
        device_uid, public_key = request.fields("deviceUid", "publicKey")
        printable(device_uid)
        try:
            raw = base64.b64decode(public_key, validate=True)
            Ed25519PublicKey.from_public_bytes(raw)
        except ValueError:
            raise Reject(400, "invalid_request") from None
        challenge_id = str(uuid.uuid4())
        expires = int(self.clock()) + CHALLENGE_SECONDS
        text = "\n".join(("mobe-user-key-stand-in-v1", account.uid, device_uid, public_key, challenge_id,
                          secrets.token_urlsafe(32)))
        key_id = "ed25519:" + hashlib.sha256(raw).hexdigest()[:32]
        self.challenges[challenge_id] = {"uid": account.uid, "deviceUid": device_uid, "publicKey": public_key,
                                         "keyId": key_id, "text": text, "expires": expires}
        return 200, {"challengeId": challenge_id, "challenge": text, "expiresAt": expires, "keyId": key_id}

    def user_key_bind(self, request: Request) -> tuple:
        account = self.account_for(request)
        challenge_id, proof = request.fields("challengeId", "proof")
        entry = self.challenges.get(challenge_id)
        if entry is None or entry["uid"] != account.uid or entry["expires"] <= self.clock():
            raise Reject(404, "challenge_not_found")
        del self.challenges[challenge_id]
        try:
            key = Ed25519PublicKey.from_public_bytes(base64.b64decode(entry["publicKey"], validate=True))
            key.verify(base64.b64decode(proof, validate=True), entry["text"].encode("utf-8"))
        except (ValueError, InvalidSignature):
            raise Reject(400, "invalid_proof") from None
        now = int(self.clock())
        expires = now + 7 * 86400
        binding = self.sign("mobe-user-key-binding+jwt", {
            "iss": self.origin, "aud": "mobe-user-key", "sub": account.uid, "name": account.username,
            "owner": "mobe", "keyId": entry["keyId"], "publicKey": entry["publicKey"], "keyAlg": "Ed25519",
            "deviceUid": entry["deviceUid"], "iat": now, "nbf": now, "exp": expires, "jti": secrets.token_urlsafe(16),
        })
        self.bindings[(account.uid, entry["keyId"])] = binding
        return 200, {"binding": binding, "expiresAt": expires, "keyId": entry["keyId"]}

    def user_key_lookup(self, request: Request) -> tuple:
        account = self.account_for(request)
        subject, key_id = request.fields("subject", "keyId")
        if subject != account.uid:
            raise Reject(403, "forbidden")
        now = int(self.clock())
        revocations = self.sign("mobe-user-key-revocations+jwt", {
            "iss": self.origin, "aud": "mobe-user-key", "sub": subject, "seq": 0, "revokedKeyIds": [],
            "iat": now, "exp": now + 3600,
        })
        return 200, {"binding": self.bindings.get((subject, key_id)), "revocations": revocations}


def write_certificates(folder: Path) -> tuple[Path, Path, Path]:
    """A throwaway CA and one server certificate for 127.0.0.1; returns the CA, certificate and key files."""
    now = datetime.datetime.now(datetime.UTC)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "sign-in stand-in CA")])

    def build(subject: x509.Name, key: rsa.RSAPrivateKey, extensions: list) -> x509.Certificate:
        builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(ca_name).public_key(key.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
                   .not_valid_after(now + datetime.timedelta(days=2))
                   .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                   .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False))
        for extension, critical in extensions:
            builder = builder.add_extension(extension, critical=critical)
        return builder.sign(ca_key, hashes.SHA256())

    def usage(*enabled: str) -> x509.KeyUsage:
        names = ("digital_signature", "content_commitment", "key_encipherment", "data_encipherment",
                 "key_agreement", "key_cert_sign", "crl_sign", "encipher_only", "decipher_only")
        return x509.KeyUsage(**{name: name in enabled for name in names})

    ca = build(ca_name, ca_key, [(x509.BasicConstraints(ca=True, path_length=0), True),
                                 (usage("key_cert_sign", "crl_sign"), True)])
    server = build(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")]), server_key, [
        (x509.BasicConstraints(ca=False, path_length=None), True),
        (usage("digital_signature", "key_encipherment"), True),
        (x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False),
        (x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False),
    ])
    paths = folder / "ca.pem", folder / "server.pem", folder / "server.key"
    paths[0].write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    paths[1].write_bytes(server.public_bytes(serialization.Encoding.PEM))
    paths[2].touch(mode=0o600)
    paths[2].write_bytes(server_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                  serialization.NoEncryption()))
    return paths


class Server(ThreadingHTTPServer):
    """HTTPS on 127.0.0.1 for one ``Issuer``; a context manager that serves on its own thread."""

    daemon_threads = True
    block_on_close = False

    def __init__(self, issuer: Issuer, certificate: Path, key: Path, log: Any = None) -> None:
        self.issuer = issuer
        self.log = log or sys.stderr
        self.log_lock = threading.Lock()
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(certificate, key)
        super().__init__(("127.0.0.1", 0), _Handler)
        issuer.origin = f"https://127.0.0.1:{self.server_address[1]}"
        self.thread = threading.Thread(target=self.serve_forever, name="signin-stand-in", daemon=True)

    def get_request(self) -> tuple[ssl.SSLSocket, Any]:
        connection, address = self.socket.accept()
        connection.settimeout(30)
        return self.context.wrap_socket(connection, server_side=True, do_handshake_on_connect=False), address

    def write_log(self, line: str) -> None:
        with self.log_lock:
            print(f"signin-stand-in {line}", file=self.log, flush=True)

    def handle_error(self, request: Any, client_address: Any) -> None:
        self.write_log(f"connection {type(sys.exc_info()[1]).__name__}")

    def __enter__(self) -> Server:
        self.thread.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self.shutdown()
        self.server_close()
        self.thread.join(timeout=5)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: Server

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def handle_request(self) -> None:
        length = self.headers.get("Content-Length") or "0"
        if not length.isdecimal() or int(length) > MAX_BODY:
            template, status, value, extra = "<oversized>", 413, {"error": "invalid_request"}, {}
            self.close_connection = True
        else:
            body = self.rfile.read(int(length))
            template, status, value, extra = self.server.issuer.answer(self.command, self.path, self.headers, body)
        raw = json.dumps(value).encode("utf-8")
        method = self.command if self.command in ("GET", "POST") else "OTHER"
        self.server.write_log(f"{method} {template} {status}")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for name, header in extra.items():
            self.send_header(name, header)
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = handle_request
