# Decision record (P2 BetterAuth mailbox public org address, 2026-12-09):
# - Public org addresses encode strictly four fields:
#   {org, issuer, mailboxId, authorityServerPublic}.
# - Transport endpoints, WireGuard PSKs, tailnetId, and mailbox capability
#   secrets are forbidden in the address schema and rejected if present.
# - ``issuer`` is normalized via ``normalize_issuer`` and must use HTTPS.
"""Strict codec for public ``mobe-org:v1:`` BetterAuth mailbox addresses."""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
import json
import re
from typing import Any
from urllib.parse import urlsplit

from mobe.identity import normalize_issuer, org_space_name

ADDRESS_SCHEME = "mobe-org:v1:"
_KEY = re.compile(r"nodekey:[0-9a-f]{64}\Z")
_ZERO_KEY = "nodekey:" + "0" * 64
_WIRE_KEY = re.compile(r"[A-Za-z0-9_-]{43}\Z")
_MAILBOX_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
_ADDRESS_KEYS = frozenset({"org", "issuer", "mailboxId", "authorityServerPublic"})


@dataclass(frozen=True, slots=True)
class OrgAddress:
    """Public org address pinning org, BetterAuth issuer, mailbox, and authority key."""

    org: str
    issuer: str
    mailbox_id: str
    authority_server_public: str


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def validate_org_name(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("org must be a string")
    org_space_name(value)
    return value


def validate_issuer(value: object) -> str:
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ValueError("issuer must be a non-empty HTTPS URL")
    normalized = normalize_issuer(value)
    parts = urlsplit(normalized)
    if parts.scheme != "https" or not parts.netloc or parts.query or parts.fragment:
        raise ValueError("issuer must be a clean HTTPS URL")
    return normalized


def validate_mailbox_id(value: object) -> str:
    if not isinstance(value, str) or _MAILBOX_ID.match(value) is None:
        raise ValueError("mailboxId is invalid")
    return value


def validate_nodekey(value: object, label: str = "authorityServerPublic") -> str:
    if not isinstance(value, str) or _KEY.match(value) is None or value == _ZERO_KEY:
        raise ValueError(f"{label} must be a non-zero nodekey")
    return value


def normalize_wire_nodekey(value: object) -> str | None:
    """Parse either canonical ``nodekey:<hex>`` or 43-char unpadded base64url into a non-zero nodekey."""

    if not isinstance(value, str) or not value:
        return None
    try:
        return validate_nodekey(value, "key")
    except ValueError:
        pass
    if _WIRE_KEY.match(value) is None:
        return None
    try:
        raw = base64.urlsafe_b64decode(value + "=")
    except (binascii.Error, ValueError):
        return None
    if len(raw) != 32 or base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != value:
        return None
    try:
        return validate_nodekey(f"nodekey:{raw.hex()}", "key")
    except ValueError:
        return None


def encode_address(address: OrgAddress) -> str:
    """Encode ``mobe-org:v1:`` + unpadded base64url canonical JSON."""

    record = {
        "org": validate_org_name(address.org),
        "issuer": validate_issuer(address.issuer),
        "mailboxId": validate_mailbox_id(address.mailbox_id),
        "authorityServerPublic": validate_nodekey(address.authority_server_public),
    }
    payload = json.dumps(record, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return ADDRESS_SCHEME + base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")


def decode_address(text: object) -> OrgAddress:
    """Decode and strictly validate one ``mobe-org:v1:`` public org address."""

    if not isinstance(text, str):
        raise ValueError("org address must be a string")
    candidate = text.strip()
    if len(candidate) >= 2 and candidate[0] == candidate[-1] and candidate[0] in ("'", '"'):
        candidate = candidate[1:-1].strip()
    if not candidate.startswith(ADDRESS_SCHEME):
        raise ValueError(f"org address must start with {ADDRESS_SCHEME!r}")
    body = candidate[len(ADDRESS_SCHEME):]
    if not body:
        raise ValueError("org address payload is empty")
    try:
        payload = base64.b64decode(body + "=" * (-len(body) % 4), altchars=b"-_", validate=True)
        record = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_object)
    except (binascii.Error, ValueError, UnicodeDecodeError) as error:
        raise ValueError("org address payload is not base64url JSON") from error
    if not isinstance(record, dict) or set(record) != _ADDRESS_KEYS:
        raise ValueError("org address fields are invalid")
    return OrgAddress(
        org=validate_org_name(record["org"]),
        issuer=validate_issuer(record["issuer"]),
        mailbox_id=validate_mailbox_id(record["mailboxId"]),
        authority_server_public=validate_nodekey(record["authorityServerPublic"]),
    )


__all__ = [
    "ADDRESS_SCHEME",
    "OrgAddress",
    "decode_address",
    "encode_address",
    "normalize_wire_nodekey",
    "validate_issuer",
    "validate_mailbox_id",
    "validate_nodekey",
    "validate_org_name",
]
