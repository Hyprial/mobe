"""Exchange a one-use invitation through an issuer-signed, device-bound mailbox request."""

import base64
import binascii
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import secrets

from ..address import OrgAddressV2, decode_address_v2, encode_address_v2, validate_nodekey

_PREFIXES = ("mobe://join#v4.", "mobe-invite:v4:", "v4.")
MAX_AGE_MS = 3_600_000


def _base64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _payload(value: object) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        if len(text) > 1 and text[0] in ("'", '"') and text[-1] == text[0]:
            text = text[1:-1].strip()
        for prefix in _PREFIXES:
            if text.startswith(prefix):
                return text[len(prefix):]
    return None


def is_account_invitation(value: str) -> bool:
    return _payload(value) is not None


def request_nonce(verifier: bytes, address: OrgAddressV2, expires: int, sub: str, owner: str, key: str) -> str:
    """Bind the signed 16-byte mailbox nonce to the invitation, account and device."""
    message = json.dumps(
        ["mobe.org.invite.v4", encode_address_v2(address), expires, sub, owner, validate_nodekey(key)],
        separators=(",", ":"),
    ).encode("ascii")
    return _base64(hmac.digest(verifier, message, "sha256")[:16])


@dataclass(frozen=True, slots=True)
class AccountInvitation:
    address: OrgAddressV2
    expires_at_ms: int
    secret: bytes = field(repr=False)

    @classmethod
    def create(cls, address: OrgAddressV2, expires_at_ms: int) -> "AccountInvitation":
        return cls(address, expires_at_ms, secrets.token_bytes(32))

    @property
    def verifier(self) -> bytes:
        return hashlib.sha256(self.secret).digest()

    def nonce(self, sub: str, owner: str, key: str) -> str:
        return request_nonce(self.verifier, self.address, self.expires_at_ms, sub, owner, key)

    def _payload(self) -> str:
        return _base64(self.secret + self.expires_at_ms.to_bytes(8) + encode_address_v2(self.address).encode("ascii"))

    @property
    def link(self) -> str:
        return _PREFIXES[0] + self._payload()

    @property
    def code(self) -> str:
        return _PREFIXES[1] + self._payload()


def open_invitation(value: str) -> AccountInvitation:
    payload = _payload(value)
    if not payload or len(payload) > 8192:
        raise ValueError("Invalid account invitation")
    try:
        raw = base64.b64decode(payload + "=" * (-len(payload) % 4), altchars=b"-_", validate=True)
        result = AccountInvitation(
            decode_address_v2(raw[40:].decode("ascii")), int.from_bytes(raw[32:40]), raw[:32],
        )
        if result.expires_at_ms and result._payload() == payload:
            return result
    except (ValueError, UnicodeError, binascii.Error):
        pass
    raise ValueError("Invalid account invitation")
