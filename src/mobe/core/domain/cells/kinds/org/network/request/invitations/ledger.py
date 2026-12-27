"""Private one-use invitation ledger. Mutations run under the existing org mailbox lock."""

from dataclasses import dataclass, field
import hmac
from pathlib import Path

from ..address import OrgAddressV2, decode_address_v2, encode_address_v2
from ..ports import VerifiedMailboxRequest
from ..store import MailboxStoreError, _digest, _read_json, _root, _write_json, read_private_mailbox
from .voucher import MAX_AGE_MS, AccountInvitation, request_nonce

_LIMIT = 128


class InvitationLedgerFull(MailboxStoreError):
    """The organization already has the largest number of unexpired invitations."""

    def __init__(self, retry_after_ms: int) -> None:
        super().__init__("Too many unexpired invitations")
        self.retry_after_ms = retry_after_ms


@dataclass(slots=True)
class InvitationBox:
    address: OrgAddressV2
    tailnet_id: str
    grants: dict[str, list] = field(repr=False, default_factory=dict)
    cursor: str | None = None
    closed_for: dict[str, list[str]] = field(repr=False, default_factory=dict)
    closed_removals: dict[str, str] = field(repr=False, default_factory=dict)

    def active(self, now_ms: int) -> bool:
        return any(expiry > now_ms for expiry, _ in self.grants.values())

    def save(self, home: Path) -> None:
        _write_json(_path(home, self.address.org_id), {
            "version": 1, "address": encode_address_v2(self.address), "tailnetId": self.tailnet_id,
            "grants": self.grants, "cursor": self.cursor,
            **({"closure": {"closedFor": self.closed_for, "removals": self.closed_removals}} if self.closed_removals else {}),
        })

    def prune(self, now_ms: int) -> None:
        self.grants = {key: pair for key, pair in self.grants.items() if pair[0] > now_ms}
        self.closed_for = {
            owner: sorted(active) for owner, digests in self.closed_for.items()
            if (active := self.grants.keys() & set(digests))
        }


def _path(home: Path, space_id: str) -> Path:
    return _root(home) / "invitations" / f"{_digest(space_id)}.json"


def _is_digest(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def invitation_box(home: Path, space_id: str) -> InvitationBox | None:
    data = _read_json(_path(home, space_id))
    if data is None:
        return None
    try:
        closure = data.get("closure", {})
        if not isinstance(closure, dict):
            raise ValueError("invalid invitation closure")
        box = InvitationBox(
            decode_address_v2(data["address"]), data["tailnetId"], data["grants"], data["cursor"],
            closure.get("closedFor", {}), closure.get("removals", {}),
        )
        if (
            data["version"] == 1 and box.address.org_id == space_id
            and isinstance(box.tailnet_id, str) and box.tailnet_id
            and (box.cursor is None or isinstance(box.cursor, str))
            and isinstance(box.grants, dict) and len(box.grants) <= _LIMIT
            and isinstance(box.closed_removals, dict) and all(isinstance(op, str) for op in box.closed_removals.values())
            and isinstance(box.closed_for, dict) and all(
                isinstance(keys, list) and all(_is_digest(key) and key in box.grants for key in keys)
                for keys in box.closed_for.values()
            )
            and all(
                _is_digest(key) and isinstance(pair, list) and len(pair) == 2 and type(pair[0]) is int
                and (pair[1] is None or _is_digest(pair[1])) for key, pair in box.grants.items()
            )
        ):
            return box
    except (ValueError, KeyError, TypeError):
        pass
    raise MailboxStoreError("Invalid invitation ledger")


def close_invitations(home: Path, space_id: str, owner: str, operation_id: str, *, now_ms: int, leave: bool) -> None:
    """Close the links present on the first attempt, including an empty snapshot."""
    owner = owner.removeprefix("user:")
    slot = f"{'leave' if leave else 'remove'}:{owner}"
    empty = _root(home) / "invitation-removals" / f"{_digest(space_id, slot)}.json"
    if _read_json(empty) == {"operationId": operation_id}:
        return
    box = invitation_box(home, space_id)
    if box is None:
        _write_json(empty, {"operationId": operation_id})
    elif box.closed_removals.get(slot) != operation_id:
        box.prune(now_ms)
        if box.grants:
            box.closed_for[owner] = list(box.grants)
        box.closed_removals[slot] = operation_id
        box.save(home)


def register_invitation(home: Path, ticket: AccountInvitation, *, tailnet_id: str, now_ms: int) -> None:
    address = ticket.address
    if not now_ms < ticket.expires_at_ms <= now_ms + MAX_AGE_MS:
        raise MailboxStoreError("Invitation lifetime out of range")
    public = read_private_mailbox(home, address.org_id)
    if public and public["mailboxId"] == address.mailbox_id:
        raise MailboxStoreError("Invitation mailbox must be separate")
    box = invitation_box(home, address.org_id)
    if box is None:
        box = InvitationBox(address, tailnet_id)
    elif not box.active(now_ms):
        box = InvitationBox(address, tailnet_id, closed_removals=box.closed_removals)
    if box.address != address or box.tailnet_id != tailnet_id:
        raise MailboxStoreError("Active invitation authority changed")
    box.prune(now_ms)
    key = ticket.verifier.hex()
    if len(box.grants) >= _LIMIT:
        raise InvitationLedgerFull(min(expiry for expiry, _ in box.grants.values()) - now_ms)
    if key in box.grants:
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
        if max(now_ms, verified.iat_ms) >= expiry:
            return "INVITE_EXPIRED"
        if key in box.closed_for.get(verified.preferred_username, ()):
            return "INVITE_WITHDRAWN"
        claim = _digest(verified.request_id, nonce)
        if claimed is not None and claim != claimed:
            return "INVITE_CONSUMED"
        if reserve and claimed is None:
            box.grants[key] = [expiry, claim]
            box.save(home)
        return expiry
    return "INVITE_INVALID"


def reserved_invitation_refusal(home: Path, saved: dict, *, now_ms: int) -> str | None:
    box = invitation_box(home, saved["spaceId"])
    if box and (box.tailnet_id, box.address.mailbox_id) == (saved["tailnetId"], saved["mailboxId"]):
        claim = _digest(saved["requestId"], saved["invitationNonce"])
        for key, (expiry, claimed) in box.grants.items():
            if claimed == claim:
                if expiry <= now_ms:
                    return "INVITE_EXPIRED"
                if key in box.closed_for.get(saved["preferredUsername"], ()):
                    return "INVITE_WITHDRAWN"
                return None
    return "INVITE_INVALID"
