"""Private one-use invitation ledger. Mutations run under the existing org mailbox lock."""

from dataclasses import dataclass, field
import hmac
from pathlib import Path

from ..address import OrgAddressV2, decode_address_v2, encode_address_v2
from ..ports import VerifiedMailboxRequest
from ..store import MailboxStoreError, _digest, _read_json, _root, _write_json, read_private_mailbox
from .voucher import MAX_AGE_MS, AccountInvitation, request_nonce

_LIMIT = 128


@dataclass(slots=True)
class InvitationBox:
    address: OrgAddressV2
    tailnet_id: str
    grants: dict[str, list] = field(repr=False, default_factory=dict)
    cursor: str | None = None

    def active(self, now_ms: int) -> bool:
        return any(now_ms < expiry <= now_ms + MAX_AGE_MS for expiry, _ in self.grants.values())

    def save(self, home: Path) -> None:
        _write_json(_path(home, self.address.org_id), {
            "version": 1, "address": encode_address_v2(self.address), "tailnetId": self.tailnet_id,
            "grants": self.grants, "cursor": self.cursor,
        })


def _path(home: Path, space_id: str) -> Path:
    return _root(home) / "invitations" / f"{_digest(space_id)}.json"


def _is_digest(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def invitation_box(home: Path, space_id: str) -> InvitationBox | None:
    data = _read_json(_path(home, space_id))
    if data is None:
        return None
    try:
        box = InvitationBox(decode_address_v2(data["address"]), data["tailnetId"], data["grants"], data["cursor"])
        if (
            data["version"] == 1 and box.address.org_id == space_id
            and isinstance(box.tailnet_id, str) and box.tailnet_id
            and (box.cursor is None or isinstance(box.cursor, str))
            and isinstance(box.grants, dict) and len(box.grants) <= _LIMIT
            and all(
                _is_digest(key) and isinstance(pair, list) and len(pair) == 2 and type(pair[0]) is int
                and (pair[1] is None or _is_digest(pair[1])) for key, pair in box.grants.items()
            )
        ):
            return box
    except (ValueError, KeyError, TypeError):
        pass
    raise MailboxStoreError("Invalid invitation ledger")


def register_invitation(home: Path, ticket: AccountInvitation, *, tailnet_id: str, now_ms: int) -> None:
    address = ticket.address
    if not now_ms < ticket.expires_at_ms <= now_ms + MAX_AGE_MS:
        raise MailboxStoreError("Invitation lifetime out of range")
    public = read_private_mailbox(home, address.org_id)
    if public and public["mailboxId"] == address.mailbox_id:
        raise MailboxStoreError("Invitation mailbox must be separate")
    box = invitation_box(home, address.org_id)
    if box is None or not box.active(now_ms):
        box = InvitationBox(address, tailnet_id)
    if box.address != address or box.tailnet_id != tailnet_id:
        raise MailboxStoreError("Active invitation authority changed")
    box.grants = {key: pair for key, pair in box.grants.items() if pair[0] > now_ms}
    key = ticket.verifier.hex()
    if len(box.grants) >= _LIMIT or key in box.grants:
        raise MailboxStoreError("Cannot add another invitation")
    box.grants[key] = [ticket.expires_at_ms, None]
    box.save(home)


def resolve_proof(
    home: Path, space_id: str, tailnet_id: str, verified: VerifiedMailboxRequest,
    *, now_ms: int, reserve: bool,
) -> int | str:
    """Return the absolute expiry or a rejection. Reserve only after the admission checks."""
    box = invitation_box(home, space_id)
    nonce = verified.nonce
    if (
        not box or box.tailnet_id != tailnet_id
        or (box.address.issuer, box.address.mailbox_id) != (verified.issuer, verified.mailbox_id)
        or not isinstance(nonce, str) or not nonce.isascii() or len(nonce) != 22
    ):
        return "INVITE_INVALID"
    for key, (expiry, claimed) in box.grants.items():
        expected = request_nonce(
            bytes.fromhex(key), box.address, expiry, verified.sub, verified.preferred_username,
            verified.device_public_key,
        )
        if not hmac.compare_digest(nonce, expected):
            continue
        if not now_ms < expiry <= now_ms + MAX_AGE_MS:
            return "INVITE_EXPIRED"
        claim = _digest(verified.request_id, nonce)
        if claimed is not None and claim != claimed:
            return "INVITE_CONSUMED"
        if reserve and claimed is None:
            box.grants[key] = [expiry, claim]
            box.save(home)
        return expiry
    return "INVITE_INVALID"
