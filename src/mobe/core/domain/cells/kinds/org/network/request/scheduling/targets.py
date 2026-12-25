"""Read the local mailbox state used to set query deadlines."""

from pathlib import Path
from typing import Any

from ..invitations.ledger import invitation_box
from ..invitations.polling import poll_targets
from ..store import MailboxStoreError
from . import RECENT_SECONDS, MailboxKey, MailboxWork


def scheduled_mailboxes(app: Any, space_id: str, now_ms: int, now: float) -> list[MailboxWork]:
    from ...authorities.login import waiting

    pending = waiting(app).get(space_id)
    if pending is not None:
        started = pending.started_at_ms
        recent_until = float("-inf") if started is None else now + (started - now_ms) / 1000 + RECENT_SECONDS
        return [MailboxWork(MailboxKey(space_id, pending.address.mailbox_id, "device-sync"), recent_until)]
    home = Path(app.mobe_home)
    facade = getattr(getattr(app, "_orgfs_runtime", None), "facade", None)
    if facade is None:
        return []
    work = []
    for target in poll_targets(home, facade, space_id, now_ms, getattr(app, "_request_mailbox_ports", None)):
        if target.invitation_only:
            from ...service import DEFAULT_INVITE_TTL_SECONDS

            try:
                box = invitation_box(home, space_id)
            except MailboxStoreError:
                continue
            if box is None:
                continue
            expiry_ms = max((expiry for expiry, _ in box.grants.values()), default=now_ms)
            expires_at = now + (expiry_ms - now_ms) / 1000
            work.append(MailboxWork(
                MailboxKey(space_id, target.mailbox_id, "invitation"),
                recent_until=expires_at - DEFAULT_INVITE_TTL_SECONDS + RECENT_SECONDS,
                expires_at=expires_at,
            ))
        else:
            work.append(MailboxWork(MailboxKey(space_id, target.mailbox_id, "mailbox")))
    return work
