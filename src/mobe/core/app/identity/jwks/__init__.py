"""Shared issuer-exact, same-origin RS256 JWKS parsing, bounded cache, and mailbox proof verifier.

Decisions recorded here instead of inline:

* HTTP transport is supplied by the composition root.  This module never chooses
  an issuer, never follows redirects (``_RefuseRedirect`` returns ``None``
  before any second hop can be sent), never reads account credentials, and
  never trusts token-supplied ``jku``/``x5u``/``jwk`` headers.
* ``JwksMailboxRequestVerifier`` implements ``RequestVerifierPort`` aligned with
  the BetterAuth org-request mailbox HTTP v1.2 contract (§8): RS256 only,
  ``typ == "mobe-org-request-proof+jwt"``, ``aud == "mobe-org-request-authority"``,
  required ``sub`` and opaque non-empty ``preferred_username`` (preserved
  verbatim without syntax restriction or assuming equality with ``sub``),
  mandatory raw list-item cross-checks on ``uid``/``devicePublicKey``/``nonce``
  (never skipped when absent), 22-char base64url IDs, 16-byte canonical
  base64url ``nonce``, 32-byte canonical base64url ``devicePublicKey``
  converted to typed ``nodekey:<64-lowercase-hex>``, ``exp - iat <= 5 min``,
  one forced JWKS refresh on unknown ``kid`` (key rotation), and fail-closed
  ``MailboxVerifierUnavailable`` when discovery/JWKS fails or a 5-minute proof
  needs re-polling.
* Single wire-boundary key conversion: the verifier compares the signed
  ``devicePublicKey`` claim verbatim against the raw wire field from the
  mailbox list item (32-byte canonical unpadded base64url, 43 chars), then
  converts it into typed ``nodekey:<64-lowercase-hex>`` on
  ``VerifiedMailboxRequest``.
* Proof freshness vs request expiry (§8): a pending request lives for 24 hours
  (``item.expires_at_ms``), while each proof JWT is minted per ``GET`` with a
  5-minute lifetime.  An expired 24h request raises terminal
  ``MailboxRequestInvalid("REQUEST_EXPIRED", "request-expired")``; a stale
  5-minute proof or transient ``iat`` clock skew raises
  ``MailboxVerifierUnavailable("proof-expired" | "proof-iat-future")`` so the
  authority defers and re-polls for a fresh proof instead of permanently
  refusing a live pending request.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping
import http.client
import json
import math
import re
import threading
import time
from typing import Any
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from mobe.core.domain.cells.kinds.org.interface import (
    MailboxRequestInvalid, MailboxVerifierUnavailable, VerifiedMailboxRequest,
)
from mobe.identity import HttpTransport
from mobe.kernel import IDENTITY_BINDING_JWKS_TTL_SECONDS, ipc_errors

MAILBOX_PROOF_TYP = "mobe-org-request-proof+jwt"
MAILBOX_PROOF_AUD = "mobe-org-request-authority"
MAILBOX_PROOF_MAX_TTL_MS = 300_000
_MAX_TOKEN_BYTES = 65536
_MAX_JWKS_BYTES = 1024 * 1024
_MAX_KID_BYTES = 1024
_MAX_CLAIM_LEN = 512
_MIN_RSA_BITS = 2048
_TIME_LIMIT = 2**53
_DEFAULT_CLOCK_SKEW_MS = 30_000
_DEFAULT_JWKS_TIMEOUT_S = 15.0
_HEADER_KEYS = frozenset({"alg", "kid", "typ"})
_SEGMENT_RE = re.compile(r"[A-Za-z0-9_-]+")
_WIRE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{22}$")
_WIRE_DEVICE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_WIRE_NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{22}$")


class JwksUnavailable(RuntimeError):
    """Sanitized failure of an issuer's discovery or public-key source."""


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _origin(value):
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise ValueError
    return (
        parsed.scheme,
        parsed.hostname.lower(),
        parsed.port or (443 if parsed.scheme == "https" else 80),
    )


def _integer(value):
    if not isinstance(value, str) or not value or len(value) > 8192:
        raise ValueError
    raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if base64.urlsafe_b64encode(raw).decode().rstrip("=") != value:
        raise ValueError
    return int.from_bytes(raw, "big")


def load_keys(issuer, request_json):
    """Fetch and check discovery + JWKS; never use a token's jku/x5u."""
    try:
        origin = _origin(issuer)
        discovery = request_json(f"{issuer}/.well-known/openid-configuration")
        if not isinstance(discovery, dict) or discovery.get("issuer") != issuer:
            raise ValueError
        uri = discovery.get("jwks_uri")
        if not isinstance(uri, str) or _origin(uri) != origin:
            raise ValueError
        document = request_json(uri)
        values = document.get("keys") if isinstance(document, dict) else None
        if not isinstance(values, list) or len(values) > 256:
            raise ValueError
        keys = {}
        for value in values:
            if (
                not isinstance(value, dict)
                or value.get("kty") != "RSA"
                or value.get("alg") not in (None, "RS256")
                or value.get("use") not in (None, "sig")
                or ("key_ops" in value and value["key_ops"] != ["verify"])
            ):
                continue
            kid = value.get("kid")
            if not isinstance(kid, str) or not kid or len(kid) > 1024:
                continue
            if kid in keys:
                raise ValueError
            key = rsa.RSAPublicNumbers(
                _integer(value.get("e")), _integer(value.get("n"))
            ).public_key()
            if key.key_size < _MIN_RSA_BITS:
                raise ValueError
            keys[kid] = key
        if not keys:
            raise ValueError
        return keys
    except Exception:
        raise JwksUnavailable("issuer public-key verification source unavailable") from None


class JwksSource:
    """An explicit source, with no stale-key fallback after the TTL expires."""

    def __init__(self, *, issuer, request_json, monotonic=time.monotonic):
        self.issuer, self.request_json = issuer, request_json
        self.monotonic = monotonic
        self._keys, self._loaded_at = None, None
        self._lock = threading.RLock()

    @classmethod
    def from_transport(cls, *, issuer: str, transport: HttpTransport, timeout: float) -> JwksSource:
        return cls(issuer=issuer, request_json=_build_jwks_requester(transport, timeout=timeout))

    def __call__(self, *, refresh=False):
        with self._lock:
            now = self.monotonic()
            if (
                self._keys is None
                or self._loaded_at is None
                or refresh
                or not 0 <= now - self._loaded_at < IDENTITY_BINDING_JWKS_TTL_SECONDS
            ):
                self._keys = load_keys(self.issuer, self.request_json)
                self._loaded_at = now
            return dict(self._keys)


MAX_CACHED_ISSUERS = 8


def issuer_keys_source(request_json):
    """Resolve keys for whichever issuer each call names, one cached source each.

    No issuer is bound at construction: a bootstrap daemon starts without one
    and rebinds in process after login, so callers pass the current issuer on
    every call.  Issuer strings are compared verbatim; a failed load is not
    cached (``JwksSource`` keeps keys only after a successful load); at most
    ``MAX_CACHED_ISSUERS`` sources are kept and the oldest is dropped first.
    """

    sources = {}
    lock = threading.Lock()

    def lookup(issuer, *, refresh=False):
        with lock:
            source = sources.get(issuer)
            if source is None:
                if len(sources) >= MAX_CACHED_ISSUERS:
                    sources.pop(next(iter(sources)))
                source = JwksSource(issuer=issuer, request_json=request_json)
                sources[issuer] = source
        return source(refresh=refresh)

    return lookup


def _build_jwks_requester(
    transport: HttpTransport, *, timeout: float
) -> Callable[[str], Any]:
    if not isinstance(transport, HttpTransport):
        raise TypeError("transport must be an HttpTransport")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError("timeout must be a positive number")
    static_opener = (
        None
        if transport.proxy_handler_factory is not None
        else transport.build_opener(_RefuseRedirect())
    )
    socket_timeout = float(timeout)

    def request_json(url: str) -> Any:
        req = urllib.request.Request(
            url,
            headers={
                "Accept": "application/json",
                "User-Agent": "mobe-org-request-verifier",
            },
            method="GET",
        )
        try:
            opener = (
                static_opener
                if static_opener is not None
                else transport.build_opener(_RefuseRedirect())
            )
            with opener.open(req, timeout=socket_timeout) as response:
                if int(response.status) != 200:
                    raise JwksUnavailable("issuer-http-error")
                raw = response.read(_MAX_JWKS_BYTES + 1)
                if len(raw) > _MAX_JWKS_BYTES:
                    raise JwksUnavailable("issuer-response-too-large")
        except urllib.error.HTTPError as error:
            error.close()
            raise JwksUnavailable("issuer-http-error") from None
        except (TimeoutError, urllib.error.URLError, http.client.HTTPException, OSError):
            raise JwksUnavailable("issuer-network-error") from None
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise JwksUnavailable("issuer-json-invalid") from None

    return request_json


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate field")
        out[key] = value
    return out


def _no_constant(_name: str) -> Any:
    raise ValueError("non-finite constant")


def _decode_segment(segment: str) -> bytes:
    if not _SEGMENT_RE.fullmatch(segment):
        raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "segment-alphabet")
    try:
        raw = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    except ValueError:
        raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "segment-undecodable") from None
    if base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") != segment:
        raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "segment-not-canonical")
    return raw


def _json_object(raw: bytes, label: str) -> dict[str, Any]:
    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_no_constant,
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, f"{label}-not-json") from None
    if not isinstance(value, dict):
        raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, f"{label}-not-object")
    return value


def _valid_timestamp(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and 0 <= value < _TIME_LIMIT
    )


def _valid_identity_claim(value: Any) -> str | None:
    if not isinstance(value, str) or not value or len(value) > _MAX_CLAIM_LEN:
        return None
    if any(ch.isspace() or ch == ":" or ord(ch) < 0x20 for ch in value):
        return None
    return value


def _valid_text_claim(value: Any, *, max_len: int = _MAX_CLAIM_LEN) -> str | None:
    if not isinstance(value, str) or not value or value.strip() != value or len(value) > max_len:
        return None
    if any(ord(ch) < 0x20 for ch in value):
        return None
    return value


def _valid_opaque_preferred_username(value: Any) -> str | None:
    if not isinstance(value, str) or not value or not value.strip() or len(value) > _MAX_CLAIM_LEN:
        return None
    return value


def _valid_wire_nonce(value: Any) -> str | None:
    if not isinstance(value, str) or not _WIRE_NONCE_RE.fullmatch(value):
        return None
    try:
        raw = base64.urlsafe_b64decode(value + "==")
    except ValueError:
        return None
    if len(raw) != 16:
        return None
    if base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != value:
        return None
    return value


def _valid_wire_id(value: Any) -> str | None:
    if not isinstance(value, str) or not _WIRE_ID_RE.fullmatch(value):
        return None
    return value


def _wire_base64url_to_nodekey(value: Any) -> str | None:
    if not isinstance(value, str) or not _WIRE_DEVICE_KEY_RE.fullmatch(value):
        return None
    try:
        raw = base64.urlsafe_b64decode(value + "=")
    except ValueError:
        return None
    if len(raw) != 32:
        return None
    if base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != value:
        return None
    return f"nodekey:{raw.hex()}"


def _parse_proof_jwt(token: Any) -> tuple[str, dict[str, Any], bytes, bytes]:
    if not isinstance(token, str) or not token:
        raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "missing-proof")
    try:
        size = len(token.encode("utf-8"))
    except UnicodeEncodeError:
        raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "token-encoding") from None
    if size > _MAX_TOKEN_BYTES:
        raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "token-size")
    parts = token.split(".")
    if len(parts) != 3 or not all(parts):
        raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "segments")
    header_raw, claims_raw, signature = (_decode_segment(part) for part in parts)
    header = _json_object(header_raw, "header")
    if not set(header) <= _HEADER_KEYS:
        raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "header-keys")
    if header.get("alg") != "RS256":
        raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "alg")
    if header.get("typ") != MAILBOX_PROOF_TYP:
        raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "typ")
    kid = header.get("kid")
    if (
        not isinstance(kid, str)
        or not 1 <= len(kid.encode("utf-8", "replace")) <= _MAX_KID_BYTES
    ):
        raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "kid")
    claims = _json_object(claims_raw, "claims")
    return kid, claims, f"{parts[0]}.{parts[1]}".encode("ascii"), signature


def _call_keys_source(
    source: Callable[..., Mapping[str, Any]], issuer: str, *, refresh: bool
) -> Mapping[str, Any]:
    try:
        if refresh:
            try:
                found = source(issuer, refresh=True)
            except TypeError:
                found = source(issuer)
        else:
            found = source(issuer)
    except Exception:
        raise MailboxVerifierUnavailable("issuer-unavailable") from None
    if not isinstance(found, Mapping) or not found:
        raise MailboxVerifierUnavailable("issuer-unavailable")
    return found


class JwksMailboxRequestVerifier:
    """Authority-side RS256 JWKS verifier implementing ``RequestVerifierPort``."""

    def __init__(
        self,
        *,
        transport: HttpTransport | None = None,
        keys_source: Callable[..., Mapping[str, Any]] | None = None,
        timeout: float = _DEFAULT_JWKS_TIMEOUT_S,
        clock_skew_ms: int = _DEFAULT_CLOCK_SKEW_MS,
    ) -> None:
        if keys_source is not None:
            self._keys_source = keys_source
        else:
            if transport is None:
                raise TypeError("transport is required when keys_source is not provided")
            self._keys_source = issuer_keys_source(
                _build_jwks_requester(transport, timeout=timeout)
            )
        if isinstance(clock_skew_ms, bool) or not isinstance(clock_skew_ms, int) or clock_skew_ms < 0:
            raise ValueError("clock_skew_ms must be a non-negative integer")
        self._clock_skew_ms = clock_skew_ms

    def _lookup_key(self, issuer: str, kid: str) -> rsa.RSAPublicKey:
        keys = _call_keys_source(self._keys_source, issuer, refresh=False)
        key = keys.get(kid)
        if key is None:
            keys = _call_keys_source(self._keys_source, issuer, refresh=True)
            key = keys.get(kid)
        if not isinstance(key, rsa.RSAPublicKey):
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "kid-unknown")
        if key.key_size < _MIN_RSA_BITS:
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "key-too-small")
        return key

    def verify_request(
        self,
        item: Any,
        *,
        expected_issuer: str,
        expected_mailbox_id: str,
        now_ms: int,
    ) -> Any:
        """Verify ``item.request_jwt`` against ``expected_issuer`` JWKS and mailbox bindings."""

        if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms < 0:
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "now-invalid")
        if not isinstance(expected_issuer, str) or not expected_issuer:
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "issuer-invalid")
        if not isinstance(expected_mailbox_id, str) or not expected_mailbox_id:
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "mailbox-invalid")

        kid, claims, signing_input, signature = _parse_proof_jwt(
            getattr(item, "request_jwt", None)
        )
        key = self._lookup_key(expected_issuer, kid)
        try:
            key.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
        except InvalidSignature:
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "signature") from None

        if claims.get("iss") != expected_issuer:
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "iss")
        if claims.get("aud") != MAILBOX_PROOF_AUD:
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "aud")

        sub = _valid_identity_claim(claims.get("sub"))
        if sub is None:
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "sub")
        preferred_username = _valid_opaque_preferred_username(
            claims.get("preferred_username")
        )
        if preferred_username is None:
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "preferred-username")

        request_id = _valid_wire_id(claims.get("requestId"))
        if request_id is None or request_id != getattr(item, "request_id", None):
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "request-id")

        mailbox_id = _valid_wire_id(claims.get("mailboxId"))
        if (
            mailbox_id is None
            or mailbox_id != expected_mailbox_id
            or mailbox_id != getattr(item, "mailbox_id", None)
        ):
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "mailbox-id")

        item_uid = getattr(item, "uid", None)
        if not isinstance(item_uid, str) or not item_uid or sub != item_uid:
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "uid-mismatch")

        raw_device_key = _valid_text_claim(claims.get("devicePublicKey"), max_len=4096)
        if raw_device_key is None:
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "device-public-key")
        item_key = getattr(item, "device_public_key", None)
        if not isinstance(item_key, str) or not item_key or raw_device_key != item_key:
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "device-public-key-mismatch")
        device_public_key = _wire_base64url_to_nodekey(raw_device_key)
        if device_public_key is None:
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "device-public-key")

        nonce = _valid_wire_nonce(claims.get("nonce"))
        if nonce is None:
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "nonce")
        item_nonce = getattr(item, "nonce", None)
        if not isinstance(item_nonce, str) or not item_nonce or nonce != item_nonce:
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "nonce-mismatch")

        jti = _valid_text_claim(claims.get("jti"))
        if jti is None:
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "jti")

        raw_iat = claims.get("iat")
        raw_exp = claims.get("exp")
        if not (_valid_timestamp(raw_iat) and _valid_timestamp(raw_exp)):
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "time-claims")
        iat_ms = int(raw_iat * 1000)
        exp_ms = int(raw_exp * 1000)
        if exp_ms <= iat_ms:
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "time-claims")
        if exp_ms - iat_ms > MAILBOX_PROOF_MAX_TTL_MS:
            raise MailboxRequestInvalid(ipc_errors.INVALID_REQUEST, "proof-ttl-exceeded")

        item_expires_at_ms = getattr(item, "expires_at_ms", None)
        if (
            isinstance(item_expires_at_ms, int)
            and not isinstance(item_expires_at_ms, bool)
            and item_expires_at_ms <= now_ms
        ):
            raise MailboxRequestInvalid(ipc_errors.REQUEST_EXPIRED, "request-expired")
        if iat_ms > now_ms + self._clock_skew_ms:
            raise MailboxVerifierUnavailable("proof-iat-future")
        if exp_ms <= now_ms:
            raise MailboxVerifierUnavailable("proof-expired")

        return VerifiedMailboxRequest(
            request_id=request_id,
            mailbox_id=mailbox_id,
            issuer=expected_issuer,
            sub=sub,
            preferred_username=preferred_username,
            device_public_key=device_public_key,
            iat_ms=iat_ms,
            exp_ms=exp_ms,
            nonce=nonce,
            jti=jti,
        )


__all__ = [
    "JwksMailboxRequestVerifier",
    "JwksSource",
    "JwksUnavailable",
    "MAILBOX_PROOF_AUD",
    "MAILBOX_PROOF_MAX_TTL_MS",
    "MAILBOX_PROOF_TYP",
    "MAX_CACHED_ISSUERS",
    "MailboxRequestInvalid",
    "MailboxVerifierUnavailable",
    "VerifiedMailboxRequest",
    "issuer_keys_source",
    "load_keys",
]
