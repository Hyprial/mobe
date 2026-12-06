"""Verify the existing OIDC ID token used as proof during an Org join."""

from __future__ import annotations

import base64
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from mobe.core.app.configuration.identity import bound_user_uid
from mobe.core.app.identity.jwks import JwksSource, JwksUnavailable
from mobe.kernel import is_user_id_segment


class OrgJoinProofRejected(ValueError):
    def __init__(self) -> None:
        super().__init__("Org join identity proof rejected")


@dataclass(frozen=True, slots=True)
class OrgJoinSubject:
    issuer: str
    uid: str


def _decode(segment: str) -> bytes:
    if not segment:
        raise ValueError
    decoded = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    if base64.urlsafe_b64encode(decoded).decode("ascii").rstrip("=") != segment:
        raise ValueError
    return decoded


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields: dict[str, object] = {}
    for name, value in pairs:
        if name in fields:
            raise ValueError
        fields[name] = value
    return fields


def _json_object(segment: str) -> dict[str, object]:
    value = json.loads(_decode(segment).decode("utf-8"), object_pairs_hook=_unique_fields)
    if not isinstance(value, dict):
        raise ValueError
    return value


def _numeric_date(value: object) -> bool:
    return type(value) in (int, float) and 0 <= value < 2**53 and math.isfinite(value)


def verify_org_join_id_token(
    token: str, *, issuer: str, keys: Mapping[str, rsa.RSAPublicKey], now: float,
) -> OrgJoinSubject:
    """Verify against keys obtained for the configured issuer by the caller."""
    try:
        if not isinstance(token, str) or len(token) > 65536 or not issuer or not _numeric_date(now):
            raise ValueError
        header_segment, claims_segment, signature_segment = token.split(".")
        header = _json_object(header_segment)
        kid = header.get("kid")
        if (
            header.keys() - {"alg", "kid", "typ"}
            or header.get("alg") != "RS256"
            or header.get("typ", "JWT") != "JWT"
            or not isinstance(kid, str)
            or not 0 < len(kid) <= 1024
        ):
            raise ValueError
        key = keys.get(kid)
        if not isinstance(key, rsa.RSAPublicKey) or key.key_size < 2048:
            raise ValueError
        key.verify(
            _decode(signature_segment), f"{header_segment}.{claims_segment}".encode("ascii"),
            padding.PKCS1v15(), hashes.SHA256(),
        )
        claims = _json_object(claims_segment)
        expires = claims.get("exp")
        not_before = claims.get("nbf", 0)
        subject = claims.get("sub")
        if (
            claims.get("iss") != issuer
            or claims.get("aud") != "mobe"
            or claims.get("azp", "mobe") != "mobe"
            or not _numeric_date(expires)
            or not _numeric_date(not_before)
            or not not_before <= now < expires
            or not isinstance(subject, str)
            or not is_user_id_segment("u." + subject)
        ):
            raise ValueError
        return OrgJoinSubject(issuer, "u." + subject)
    except (InvalidSignature, RecursionError, ValueError):
        raise OrgJoinProofRejected() from None


def verify_org_join_proof(token: str, *, source: JwksSource, now: float) -> OrgJoinSubject:
    """Resolve keys using the daemon's trusted discovery and JWKS source."""
    try:
        keys = source()
    except JwksUnavailable:
        raise OrgJoinProofRejected() from None
    return verify_org_join_id_token(token, issuer=source.issuer, keys=keys, now=now)


def require_serving_org_join_subject(
    subject: OrgJoinSubject, *, home: Path, owner: str, user_id: str | None, issuer: str,
) -> OrgJoinSubject:
    """Match a verified proof to the active account of the serving generation."""
    uid = bound_user_uid(home, owner, user_id, issuer)
    if uid is None or subject.issuer != issuer or subject.uid != uid:
        raise OrgJoinProofRejected()
    return subject
