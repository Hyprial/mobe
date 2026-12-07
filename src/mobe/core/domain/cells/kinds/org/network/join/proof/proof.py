"""Offline verification of an OIDC id token as an org-join proof.

Decisions recorded here instead of inline:

* Differences from the earlier C-slice verifier: ``azp`` is not checked (a
  relaxation; the measured issuer sends none), and the size limit counts UTF-8
  bytes, not characters (stricter for multi-byte input, equal for ASCII).
* Order: key-independent canonical checks first (type, byte size, exactly three
  non-empty segments, canonical base64url, duplicate JSON fields, header key
  set, ``alg``/``typ``/``kid``, claims object), then key lookup and signature,
  then ``iss``/``aud``/``sub``, then time claims, then ``expected_uid``.
  ``verify_org_join_proof`` runs the key-independent checks before it asks
  the keys source, so a malformed token never triggers a JWKS fetch and is
  refused as ``ProofInvalid`` even while the issuer is unreachable.
* ``typ`` may be absent or exactly ``JWT``; ``aud`` must be the string
  ``mobe``; timestamps must be finite non-bool numbers in ``[0, 2**53)``.
* ``verify_org_join_id_token`` is pure, and the module holds no state.
  It takes a raw key map, so it is internal: neither the package nor the
  org kind face exports it, and ``KeysProvider`` names no third-party key
  type (keys are checked to be RSA public keys inside); callers outside this
  module go through ``verify_org_join_proof`` with an injected source.
  ``verify_org_join_proof`` takes its ``KeysProvider`` as the required
  ``keys`` argument (port v2.2).  The port does not choose how keys are
  fetched: the daemon composition root builds the source (for example
  ``mobe.core.app.identity.jwks.issuer_keys_source``) and injects it into the
  authority-side redemption handler, per architecture rule A7.  A failing or
  empty source fails closed with ``IssuerUnavailable``.
* Exception details are fixed labels; no token text, key material or issuer
  response is ever placed in an exception.
* ``verify_minted_org_join_proof`` is the member-side entry (v2.1 section
  2.4, step 2 of the org-join mint): the member checks the token it has just
  minted with the same parse, signature, ``iss``/``aud``/``sub``, ``exp``,
  ``nbf`` and ``expected_uid`` checks, but does not judge ``iat`` against its
  own clock; the authority judges ``iat`` when it redeems.  ``iat`` must still
  be a valid timestamp.  ``CLIENT_AUDIENCE`` is exported because the member
  requests the token as that client.
"""

from __future__ import annotations

import base64
import json
import math
import re
from collections.abc import Callable, Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from mobe.kernel import is_user_id_segment

from .errors import IssuerUnavailable, PrincipalMismatch, ProofExpired, ProofInvalid
from .verified import VerifiedPrincipal

IAT_MAX_AGE_S = 300
IAT_CLOCK_SKEW_S = 60
MAX_TOKEN_BYTES = 65536
CLIENT_AUDIENCE = "mobe"
MIN_RSA_BITS = 2048
MAX_KID_BYTES = 1024
TIME_LIMIT = 2**53
HEADER_KEYS = frozenset({"alg", "kid", "typ"})
SEGMENT = re.compile(r"[A-Za-z0-9_-]+")

KeysProvider = Callable[[str], Mapping[str, object]]

def _invalid(label: str) -> ProofInvalid:
    return ProofInvalid(label)


def _unique_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate field")
        out[key] = value
    return out


def _no_constant(_name):
    raise ValueError("non-finite constant")


def _decode_segment(segment: str) -> bytes:
    if not SEGMENT.fullmatch(segment):
        raise _invalid("segment-alphabet")
    try:
        raw = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    except ValueError:
        raise _invalid("segment-undecodable") from None
    if base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") != segment:
        raise _invalid("segment-not-canonical")
    return raw


def _json_object(raw: bytes, label: str) -> dict:
    try:
        value = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_no_constant
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _invalid(label + "-not-json") from None
    if not isinstance(value, dict):
        raise _invalid(label + "-not-object")
    return value


def _number(value) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and 0 <= value < TIME_LIMIT
    )


def _check_header(header: dict) -> str:
    if not set(header) <= HEADER_KEYS:
        raise _invalid("header-keys")
    if header.get("alg") != "RS256":
        raise _invalid("alg")
    if "typ" in header and header["typ"] != "JWT":
        raise _invalid("typ")
    kid = header.get("kid")
    if not isinstance(kid, str) or not 1 <= len(kid.encode("utf-8", "replace")) <= MAX_KID_BYTES:
        raise _invalid("kid")
    return kid


def _check_signature(keys, kid: str, signing_input: bytes, signature: bytes) -> None:
    key = keys.get(kid) if isinstance(keys, Mapping) else None
    if not isinstance(key, rsa.RSAPublicKey):
        raise _invalid("kid-unknown")
    if key.key_size < MIN_RSA_BITS:
        raise _invalid("key-too-small")
    try:
        key.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature:
        raise _invalid("signature") from None


def _parse(token: str, now: float) -> tuple[str, dict, bytes, bytes]:
    if not _number_now(now):
        raise _invalid("now")
    if not isinstance(token, str):
        raise _invalid("token-type")
    try:
        size = len(token.encode("utf-8"))
    except UnicodeEncodeError:
        raise _invalid("token-encoding") from None
    if size > MAX_TOKEN_BYTES:
        raise _invalid("token-size")
    parts = token.split(".")
    if len(parts) != 3 or not all(parts):
        raise _invalid("segments")
    header_raw, claims_raw, signature = (_decode_segment(part) for part in parts)
    kid = _check_header(_json_object(header_raw, "header"))
    claims = _json_object(claims_raw, "claims")
    return kid, claims, (parts[0] + "." + parts[1]).encode("ascii"), signature


def _accept(
    parsed: tuple[str, dict, bytes, bytes],
    keys: Mapping[str, rsa.RSAPublicKey],
    issuer: str,
    now: float,
    expected_uid: str | None,
    judge_iat: bool = True,
) -> VerifiedPrincipal:
    kid, claims, signing_input, signature = parsed
    _check_signature(keys, kid, signing_input, signature)
    sub = claims.get("sub")
    if claims.get("iss") != issuer or claims.get("aud") != CLIENT_AUDIENCE:
        raise _invalid("iss-or-aud")
    if not isinstance(sub, str) or not is_user_id_segment("u." + sub):
        raise _invalid("sub")
    exp, iat, nbf = claims.get("exp"), claims.get("iat"), claims.get("nbf", 0)
    if not (_number(exp) and _number(iat) and _number(nbf)):
        raise _invalid("time-claims")
    if exp <= now:
        raise ProofExpired("exp")
    if judge_iat and (iat < now - IAT_MAX_AGE_S or iat > now + IAT_CLOCK_SKEW_S):
        raise ProofExpired("iat-outside-window")
    if nbf > now:
        raise ProofExpired("nbf")
    uid = "u." + sub
    if expected_uid is not None and expected_uid != uid:
        raise PrincipalMismatch("uid-differs")
    return VerifiedPrincipal(issuer, uid, None)


def verify_org_join_id_token(
    token: str,
    *,
    issuer: str,
    keys: Mapping[str, rsa.RSAPublicKey],
    now: float,
    expected_uid: str | None = None,
) -> VerifiedPrincipal:
    return _accept(_parse(token, now), keys, issuer, now, expected_uid)


def _number_now(now) -> bool:
    return (
        isinstance(now, (int, float)) and not isinstance(now, bool) and math.isfinite(now)
    )


def _verify(
    token: str,
    now: float,
    issuer: str,
    keys: KeysProvider,
    expected_uid: str | None,
    judge_iat: bool,
) -> VerifiedPrincipal:
    parsed = _parse(token, now)
    try:
        found = keys(issuer)
    except Exception:
        raise IssuerUnavailable("keys-source-failed") from None
    if not isinstance(found, Mapping) or not found:
        raise IssuerUnavailable("keys-empty")
    return _accept(parsed, found, issuer, now, expected_uid, judge_iat)


def verify_org_join_proof(
    token: str,
    now: float,
    *,
    issuer: str,
    keys: KeysProvider,
    expected_uid: str | None = None,
) -> VerifiedPrincipal:
    return _verify(token, now, issuer, keys, expected_uid, True)


def verify_minted_org_join_proof(
    token: str,
    now: float,
    *,
    issuer: str,
    keys: KeysProvider,
    expected_uid: str | None = None,
) -> VerifiedPrincipal:
    """Member-side check of a freshly minted proof; ``iat`` is not judged."""

    return _verify(token, now, issuer, keys, expected_uid, False)
