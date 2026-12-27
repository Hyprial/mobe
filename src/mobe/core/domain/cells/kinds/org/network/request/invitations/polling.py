# Decision record (replaced mailboxes, 2026-12-24):
# - The public target is the mailbox this device recorded as its own. When the
#   directory names another one, ours was replaced: it is still polled, marked
#   ``replaced``, until ``release_replaced`` lets it go. Both facts come from
#   saved records, so a restart changes nothing.
# - A public mailbox this device holds a credential for, but neither recorded
#   nor published, is served the same way: this device replaced it, or the power
#   failed between its publication and its record. It rests on that credential
#   and on the absence of a release marker. One recorded as closed is served
#   too: its cleanup failed, and the next poll finishes it.
# - It needs no saved cursor. The service lists only pending requests, at most
#   200, and a mailbox accepts at most 200 pending ones. There is one page, and
#   answered requests are not on it.
"""Keep public application and private invitation mailboxes separate, including their cursors."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..address import validate_issuer
from ..policy import read_request_mailbox_ref
from ..ports import RequestMailboxPorts
from ..store import MailboxStoreError, mailbox_space_lock, read_private_mailbox, write_private_mailbox
from .ledger import invitation_box
from .upkeep import releasing


@dataclass(frozen=True, slots=True)
class PollTarget:
    issuer: str
    mailbox_id: str
    cursor: str | None
    invitation_only: bool
    replaced: bool = False
    recorded: bool = True

    def active(self, home: Path, space_id: str, now_ms: int) -> bool:
        if releasing(home, self.mailbox_id):
            return False
        if not self.recorded:
            return True
        public = read_private_mailbox(home, space_id)
        box = invitation_box(home, space_id)
        if self.invitation_only:
            return bool(
                box and box.address.issuer == self.issuer and box.address.mailbox_id == self.mailbox_id
                and box.active(now_ms) and (not public or public["mailboxId"] != self.mailbox_id)
            )
        return bool(
            public and public["state"] == "active" and public["issuer"] == self.issuer
            and public["mailboxId"] == self.mailbox_id and (not box or box.address.mailbox_id != self.mailbox_id)
        )

    def advance(self, home: Path, org: str, space_id: str, cursor: str | None, now_ms: int) -> None:
        if not self.recorded:
            return
        with mailbox_space_lock(home, space_id):
            if not self.active(home, space_id, now_ms):
                return
            if self.invitation_only:
                box = invitation_box(home, space_id)
                if box and box.cursor == self.cursor:
                    box.cursor = cursor
                    box.save(home)
            else:
                write_private_mailbox(
                    home, org=org, space_id=space_id, issuer=self.issuer, mailbox_id=self.mailbox_id,
                    state="active", now_ms=now_ms, cursor=cursor,
                )


def has_active_invitations(home: Path, space_id: str, now_ms: int) -> bool:
    try:
        box = invitation_box(home, space_id)
        return bool(box and box.active(now_ms))
    except MailboxStoreError:
        return False


def accepts_invitations(fs: Any, space_id: str) -> bool:
    from ...binding import OrgFsError
    from ...directory import space_state_details

    try:
        state, problem = space_state_details(fs, space_id, org=space_id)
    except (OrgFsError, OSError, ValueError):
        return False
    return state == "active" or (
        state == "legacy-active" and (problem is None or problem["reason"] == "missing-state")
    )


def _unrecorded(ports: RequestMailboxPorts, space_id: str, known: set[str]) -> list[PollTarget]:
    """Public mailboxes held besides the ``known`` ones; none while the credentials cannot be read."""

    try:
        issuer = validate_issuer(ports.deployed_issuer())
        return [
            PollTarget(issuer, row.mailbox_id, None, False, replaced=True, recorded=False)
            for row in ports.mailbox.local_mailboxes()
            if row.org_id == space_id and row.mailbox_id not in known
        ]
    except Exception:  # noqa: BLE001
        return []


def poll_targets(
    home: Path, fs: Any, space_id: str, now_ms: int, ports: RequestMailboxPorts | None = None,
) -> list[PollTarget]:
    """The mailboxes to poll; only with ``ports`` those held without a record."""

    public_ref = read_request_mailbox_ref(fs, space_id)
    invited = has_active_invitations(home, space_id, now_ms) and accepts_invitations(fs, space_id)
    if not public_ref and not invited:
        return []
    try:
        with mailbox_space_lock(home, space_id):
            targets = []
            public = read_private_mailbox(home, space_id)
            if public_ref and public:
                ours = public["issuer"], public["mailboxId"]
                targets.append(PollTarget(*ours, public.get("cursor"), False, replaced=ours != public_ref))
            if public_ref and ports is not None:
                recorded = [public["mailboxId"]] if public and public["state"] != "closed" else []
                targets += _unrecorded(ports, space_id, {public_ref[1], *recorded})
            box = invitation_box(home, space_id)
            if invited and box:
                targets.append(PollTarget(box.address.issuer, box.address.mailbox_id, box.cursor, True))
            return [target for target in targets if target.active(home, space_id, now_ms)]
    except MailboxStoreError:
        return []
