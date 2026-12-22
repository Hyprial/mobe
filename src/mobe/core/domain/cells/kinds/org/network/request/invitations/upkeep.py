# Decision record (mailbox upkeep, 2026-12-21, docs/design/invite-mailbox-release-2026-12-21.md):
# - An invitation mailbox is idle while no unexpired invitation in the local
#   ledger points at it.  Idle mailboxes are closed after a day, or after an
#   hour when the account has no free mailbox left.
# - Closing takes three steps.  A marker is written under the space lock, the
#   issuer is asked to close with no lock held, and the ledger and marker are
#   removed under the lock.  The marker survives a crash or an offline issuer,
#   so the next sweep finishes the close.
# - A marked mailbox is never used again.  Issuing checks ``still_usable``
#   under the same lock that writes the marker.
# - Public mailboxes are closed here only when marked by the deletion of their
#   organization; idleness never closes them.
# - Marked mailboxes are tried last, so one the issuer keeps refusing cannot
#   use up the attempts of a reclaim.
# - A replaced mailbox no longer looks closed, so a failed publication cannot be
#   found by polling.  The address is therefore checked against the registry on
#   the first successful poll of each daemon run, and hourly after a failure.
# - No policy lock is ever taken here: a caller may hold the policy lock of
#   another organization.
"""Close mailboxes nobody uses, and replace public ones the issuer has closed."""

from collections.abc import Callable
from pathlib import Path
import time
from typing import Any

from mobe.identity import MailboxClosedError, MailboxError, MailboxNotFound, MailboxUnauthorized
from mobe.kernel import ipc_errors
from ..ports import RequestMailboxPorts, mailbox_failure_cause
from ..store import (
    MailboxStoreError, _digest, _read_json, _root, _write_json, mailbox_space_lock, read_private_mailbox,
    write_private_mailbox,
)
from .ledger import _path, invitation_box

INVITE_PREFIX = "invite:"
HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS
_SWEEP_LIMIT = 10
_RECLAIM_LIMIT = 3
_UPKEEP_INTERVAL_SECONDS = 3600.0
_REMOTE_SECONDS = 5.0
_LOCK_SECONDS = 5.0


def _marker_path(home: Path, mailbox_id: str) -> Path:
    return _root(home) / "releases" / f"{_digest(mailbox_id)}.json"


def _markers(home: Path) -> dict[str, str]:
    """Mailbox id to space id of every close that has started."""

    found = {}
    for path in sorted((_root(home) / "releases").glob("*.json")):
        try:
            row = _read_json(path) or {}
        except MailboxStoreError:
            continue
        if isinstance(row.get("mailboxId"), str) and isinstance(row.get("spaceId"), str):
            found[row["mailboxId"]] = row["spaceId"]
    return found


def _mark(home: Path, space_id: str, mailbox_id: str) -> None:
    _write_json(_marker_path(home, mailbox_id), {"version": 1, "spaceId": space_id, "mailboxId": mailbox_id})


def releasing(home: Path, mailbox_id: str) -> bool:
    return _marker_path(home, mailbox_id).exists()


def still_usable(home: Path, ports: RequestMailboxPorts, mailbox_id: str) -> bool:
    """Whether an invitation may point at the mailbox. Call under the space lock."""

    return not releasing(home, mailbox_id) and any(
        row.mailbox_id == mailbox_id for row in ports.mailbox.local_mailboxes()
    )


def mailbox_is_gone(error: Exception) -> bool:
    """The issuer said definitely that this mailbox is closed or does not exist."""

    return (
        isinstance(error, MailboxClosedError) and error.remote_error == "mailbox_closed"
        or isinstance(error, MailboxNotFound) and error.remote_error == "mailbox_not_found"
    )


def mark_deleted_org(home: Path, space_id: str) -> None:
    """Mark both mailboxes of a deleted organization. Call under its space lock."""

    public = read_private_mailbox(home, space_id)
    if public and public["state"] != "closed":
        _mark(home, space_id, public["mailboxId"])
    box = invitation_box(home, space_id)
    if box:
        _mark(home, space_id, box.address.mailbox_id)


def _idle_since(home: Path, space_id: str, row: Any) -> int:
    box = invitation_box(home, space_id)
    if box is None or box.address.mailbox_id != row.mailbox_id:
        return row.created_at_ms
    return max([row.created_at_ms, *(expiry for expiry, _ in box.grants.values())])


def _settle(home: Path, space_id: str, mailbox_id: str, now_ms: int) -> None:
    with mailbox_space_lock(home, space_id, timeout=_LOCK_SECONDS):
        box = invitation_box(home, space_id)
        if box and box.address.mailbox_id == mailbox_id:
            _path(home, space_id).unlink(missing_ok=True)
        public = read_private_mailbox(home, space_id)
        if public and public["mailboxId"] == mailbox_id and public["state"] != "closed":
            write_private_mailbox(
                home, org=public["org"], space_id=space_id, issuer=public["issuer"], mailbox_id=mailbox_id,
                state="closed", now_ms=now_ms,
            )
        _marker_path(home, mailbox_id).unlink(missing_ok=True)


def forget_closed_mailbox(home: Path, ports: RequestMailboxPorts, space_id: str, mailbox_id: str) -> None:
    """Drop the local records of a mailbox the issuer has closed, with the invitations that point at it."""

    ports.mailbox.forget_mailbox_capability(mailbox_id)
    _settle(home, space_id, mailbox_id, 0)


def _release(home: Path, ports: RequestMailboxPorts, space_id: str, row: Any, idle_ms: int, now_ms: int) -> bool:
    with mailbox_space_lock(home, space_id, timeout=_LOCK_SECONDS):
        if not releasing(home, row.mailbox_id):
            if now_ms - _idle_since(home, space_id, row) < idle_ms:
                return False
            _mark(home, space_id, row.mailbox_id)
    try:
        ports.mailbox.close_mailbox(row.mailbox_id, timeout=_REMOTE_SECONDS)
    except MailboxError as error:
        if not mailbox_is_gone(error):
            raise
        ports.mailbox.forget_mailbox_capability(row.mailbox_id)
    _settle(home, space_id, row.mailbox_id, now_ms)
    return True


def _close(
    home: Path, ports: RequestMailboxPorts, log: Callable[..., None], *, now_ms: int, idle_ms: int | None,
    limit: int, first_only: bool = False, only_space: str | None = None, running: Callable[[], bool] = lambda: True,
) -> int:
    """Close marked mailboxes and, when ``idle_ms`` is given, idle invitation mailboxes."""

    def failed(error: Exception) -> None:
        phase, reason = mailbox_failure_cause(error)
        log("warn", "org", "org.mailbox.release_failed", phase=phase, reason=reason)

    closed = 0
    try:
        marks = _markers(home)
        held = ports.mailbox.local_mailboxes()
        for mailbox_id in marks.keys() - {row.mailbox_id for row in held}:
            if only_space in (None, marks[mailbox_id]):
                _settle(home, marks[mailbox_id], mailbox_id, now_ms)
        waiting = []
        for row in held:
            marked = row.mailbox_id in marks
            if not marked and (idle_ms is None or not row.org_id.startswith(INVITE_PREFIX)):
                continue
            space_id = row.org_id.removeprefix(INVITE_PREFIX)
            if only_space not in (None, space_id):
                continue
            try:
                since = 0 if marked else _idle_since(home, space_id, row)
            except MailboxStoreError as error:
                failed(error)
                continue
            if marked or now_ms - since >= (idle_ms or 0):
                waiting.append((marked, since, space_id, row))
        waiting.sort(key=lambda item: item[:2])
        for _marked, _since, space_id, row in waiting[:limit]:
            if not running():
                break
            try:
                closed += _release(home, ports, space_id, row, idle_ms or 0, now_ms)
            except (MailboxStoreError, MailboxUnauthorized, MailboxNotFound) as error:
                failed(error)
                continue
            if closed and first_only:
                break
    except Exception as error:  # noqa: BLE001
        failed(error)
    if closed:
        log("info", "org", "org.mailbox.released", count=closed)
    return closed


def reclaim_one(home: Path, ports: RequestMailboxPorts, log: Callable[..., None], now_ms: int) -> bool:
    """Free one mailbox of the account for a create the issuer refused."""

    return _close(home, ports, log, now_ms=now_ms, idle_ms=HOUR_MS, limit=_RECLAIM_LIMIT, first_only=True) > 0


def close_deleted_org(home: Path, ports: RequestMailboxPorts, log: Callable[..., None], space_id: str) -> None:
    """Close the mailboxes marked by a deletion now; the sweep retries what fails."""

    _close(home, ports, log, now_ms=int(time.time() * 1000), idle_ms=None, limit=_SWEEP_LIMIT, only_space=space_id)


def mailbox_upkeep(
    home: Path, ports: RequestMailboxPorts, log: Callable[..., None], *,
    now_ms: Callable[[], int] = lambda: int(time.time() * 1000), running: Callable[[], bool] = lambda: True,
) -> Callable[[], None]:
    """A sweep for the mailbox worker: it runs on the first call, then at most hourly."""

    due = [0.0]

    def sweep() -> None:
        if time.monotonic() < due[0]:
            return
        due[0] = time.monotonic() + _UPKEEP_INTERVAL_SECONDS
        _close(home, ports, log, now_ms=now_ms(), idle_ms=DAY_MS, limit=_SWEEP_LIMIT, running=running)

    return sweep


def maintain_public_address(
    app: Any, org: str, closed_mailbox: str | None, *, clock: Callable[[], float] = time.monotonic,
) -> None:
    """Replace a public mailbox the issuer closed, and keep the registry on the current address.

    The address is published once per daemon run and after every replacement.
    A failure is retried at most hourly.
    """

    states = getattr(app, "_public_addresses", None)
    if states is None:
        states = app._public_addresses = {}
    admission = getattr(app, "org_request_admission", None)
    replacing, last, published = states.get(org, (None, None, False))
    if admission is None or (closed_mailbox is None and published):
        return
    if last is not None and closed_mailbox in (None, replacing) and clock() - last < _UPKEEP_INTERVAL_SECONDS:
        return
    try:
        if closed_mailbox is None:
            admission.publish_address(org)
        else:
            admission.renew(org, closed_mailbox)
        published = True
    except Exception as error:  # noqa: BLE001
        published = getattr(error, "code", None) == ipc_errors.ORG_REQUESTS_CLOSED
        if not published:
            app._log("warn", "org", "org.mailbox.renew_failed", errorClass=type(error).__name__)
    states[org] = (closed_mailbox or replacing, clock(), published)
