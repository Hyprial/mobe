# Decision record (mailbox upkeep, 2026-12-21, docs/design/invite-mailbox-release-2026-12-21.md):
# - An invitation mailbox is idle while no unexpired invitation in the local
#   ledger points at it.  Idle mailboxes are closed after a day, or after an
#   hour when the account has no free mailbox left.
# - Closing takes three steps.  A marker is written under the space lock, the
#   issuer is asked to close with no lock held, and the ledger and marker are
#   removed under the lock.  The marker survives a crash or an offline issuer,
#   so the next sweep finishes the close, except for replaced public mailboxes.
# - A mailbox is not used while it is marked.  Issuing checks ``still_usable``
#   under the same lock that writes the marker.
# - Public mailboxes are closed here only when marked, by the deletion of their
#   organization or by the release of a replaced one; idleness never closes them.
#   A deletion marks every public mailbox held for the organization, and its
#   markers are never taken back.
# - Marked mailboxes are tried last, so one the issuer keeps refusing cannot
#   use up the attempts of a reclaim.
# - A replaced mailbox no longer looks closed, so a failed publication cannot be
#   found by polling.  The address is therefore checked against the registry on
#   the first successful poll of each daemon run, and hourly after a failure.
# - Backfill checks one rule on every scan (2026-12-24): this device must have
#   a usable credential and a matching record for the mailbox the directory
#   publishes. Otherwise it is rebuilt, unless another management device may be
#   receiving; that is excluded when the mailbox was ours or this device is the
#   only authority. Whatever cannot be read is unknown and waits for a later scan.
# - The scan hands over the mailbox it saw published. When the directory names
#   another one by then, nothing is opened and the next scan decides again.
# - A replaced mailbox, whether by another device or by this one, may still hold
#   requests, and the registry may still send applicants to it. The worker keeps
#   polling it, and it is released only after a poll left nothing to do in it,
#   when the registry does not name it, and when a fresh read under the policy
#   lock still finds another mailbox published. The registry is read only once
#   the first holds, and at most every five minutes. The caller polls only as a
#   live authority. Each mailbox is released on its own, never together with
#   another one.
# - An address may reach the registry after its mailbox was marked. A public
#   mailbox of an active organization is therefore looked up again right before
#   it is closed, here and when making room for another one. If the registry or
#   the directory names it, or cannot be read, the marker is removed: a marked
#   mailbox takes no requests, so it is served and must be found empty again.
#   After an ordinary replacement the old mailbox therefore stays until the new
#   address is registered.
# - A replaced public mailbox is closed only shortly after a poll found it empty.
#   The marker carries the time that listing was asked for. When the close fails,
#   or that time is more than two minutes ago, in the future or from another run
#   of the daemon, the marker is removed as well. Without a marker, making room
#   leaves a public mailbox alone.
#   Marking again waits for the five minutes above, so this does not loop fast.
#   If the issuer did close it, the next poll settles it.
# - Only the issuer's exact answer that a credential is invalid makes it
#   unusable. A public mailbox is then replaced like a closed one, and its
#   credential is dropped here, since this device can never close it. Invitation
#   mailboxes keep their retries.
# - Backfill retries an organization refused for a full account every six to
#   seven hours.
# - The policy lock is taken here only by the release of a replaced mailbox,
#   without waiting, so a mailbox about to be published is never released. No
#   other function here takes one: a caller may hold the policy lock of another
#   organization.
"""Close mailboxes nobody uses, and replace public ones the issuer has closed."""

from collections.abc import Callable, Iterator, Mapping, Set
from contextlib import AbstractContextManager, ExitStack, contextmanager, suppress
from pathlib import Path
import random
from threading import Lock
import time
from typing import Any
import uuid

from mobe.core.domain.cells.kinds.user.interface import (
    MailboxCapabilityMissing,
    MailboxUnauthorized,
)
from mobe.identity import MailboxClosedError, MailboxError, MailboxNotFound, org_from_space_name
from mobe.kernel import FileLockBusy, ipc_errors
from ..address import decode_address_v2
from ..ports import LocalMailbox, RequestMailboxPorts, ScannedMailbox, mailbox_failure_cause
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
_LOCK_RETRY_SECONDS = 0.25
_RELEASE_RETRY_SECONDS = 5.0
_BACKFILL_FIRST_MIN = 60.0
_BACKFILL_FIRST_MAX = 600.0
_BACKFILL_GAP_MIN = 3600.0
_BACKFILL_GAP_MAX = 7200.0
_BACKFILL_RESCAN_MIN = 300.0
_BACKFILL_RESCAN_MAX = 600.0
_BACKFILL_JITTER_MIN = 5.0
_BACKFILL_JITTER_MAX = 30.0
_BACKFILL_CAPPED_MIN = 6 * 3600.0
_BACKFILL_CAPPED_MAX = 7 * 3600.0
_REPLACED_RETRY_SECONDS = 300.0
_EMPTY_TRUST_MS = 120_000
_RUN = uuid.uuid4().hex
_CLOSED = "org.mailbox.released"
_DROPPED = "org.mailbox.credential_dropped"
_unmatched_warning_due = 0.0
_unmatched_warning_lock = Lock()


def _marker_path(home: Path, mailbox_id: str) -> Path:
    return _root(home) / "releases" / f"{_digest(mailbox_id)}.json"


def _markers(home: Path, deferred: Set[Path] = frozenset()) -> tuple[dict[str, str], set[Path]]:
    """Return readable bindings and marker files without a usable binding."""

    found = {}
    unreadable = set()
    for path in sorted((_root(home) / "releases").glob("*.json")):
        if path in deferred:
            unreadable.add(path)
            continue
        try:
            row = _read_json(path)
        except (MailboxStoreError, OSError):
            unreadable.add(path)
            continue
        if row is None:
            continue
        mailbox_id, space_id = row.get("mailboxId"), row.get("spaceId")
        if (isinstance(mailbox_id, str) and mailbox_id and isinstance(space_id, str) and space_id
                and _marker_path(home, mailbox_id) == path):
            found[mailbox_id] = space_id
        else:
            unreadable.add(path)
    return found, unreadable


def _recover_markers(home: Path, unreadable: set[Path], held: tuple[LocalMailbox, ...]) -> dict[Path, tuple[str, str]]:
    """Recover unreadable bindings only from the account's held mailbox IDs."""

    return {
        path: (row.mailbox_id, row.org_id.removeprefix(INVITE_PREFIX))
        for row in held if (path := _marker_path(home, row.mailbox_id)) in unreadable
    }


def mailbox_close_pending(home: Path, space_id: str) -> bool:
    """An unreadable marker still counts if its filename matches this space's local mailbox records.

    Other unreadable markers cannot be attributed to this deletion and do not affect its receipt.
    """

    marks, unreadable = _markers(home)
    if space_id in marks.values():
        return True
    if unreadable:
        with suppress(MailboxStoreError):
            public = read_private_mailbox(home, space_id)
            if public and _marker_path(home, public["mailboxId"]) in unreadable:
                return True
        with suppress(MailboxStoreError):
            box = invitation_box(home, space_id)
            if box and _marker_path(home, box.address.mailbox_id) in unreadable:
                return True
    return False


def _mark(
    home: Path, space_id: str, mailbox_id: str, *, deleted: bool = False, emptied_at_ms: int | None = None,
) -> None:
    row = {
        "version": 1, "spaceId": space_id, "mailboxId": mailbox_id, "run": _RUN, "deleted": deleted,
        "emptiedAtMs": emptied_at_ms,
    }
    _write_json(_marker_path(home, mailbox_id), row)


def _marked_by_deletion(home: Path, mailbox_id: str) -> bool:
    """Raise when the marker cannot be read. One without a run is from a version that marked no replaced mailbox."""

    row = _read_json(_marker_path(home, mailbox_id))
    return row is not None and (row.get("deleted") is True or "run" not in row)


def _emptied_just_now(home: Path, mailbox_id: str) -> bool:
    row = _read_json(_marker_path(home, mailbox_id)) or {}
    emptied = row.get("emptiedAtMs")
    return row.get("run") == _RUN and type(emptied) is int and 0 <= time.time() * 1000 - emptied <= _EMPTY_TRUST_MS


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


def credential_is_refused(error: Exception) -> bool:
    """The issuer said definitely that the credential of this mailbox is not valid."""

    return (
        isinstance(error, MailboxUnauthorized) and error.detail == "authority-unauthenticated"
        and error.remote_error == "invalid_capability"
    )


def mark_deleted_org(
    home: Path, space_id: str, ports: RequestMailboxPorts | None = None,
    log: Callable[..., None] = lambda *_args, **_fields: None,
) -> None:
    """Mark every mailbox of a deleted organization. Call under its space lock.

    Mailboxes without a record are found through ``ports``. A credential store
    that cannot be read now is logged and does not stop the deletion.
    """

    public = read_private_mailbox(home, space_id)
    if public and public["state"] != "closed":
        _mark(home, space_id, public["mailboxId"], deleted=True)
    box = invitation_box(home, space_id)
    if box:
        _mark(home, space_id, box.address.mailbox_id, deleted=True)
    try:
        held = () if ports is None else ports.mailbox.local_mailboxes()
    except Exception as error:  # noqa: BLE001
        _release_failed(log, error)
        return
    for row in held:
        if row.org_id == space_id:
            _mark(home, space_id, row.mailbox_id, deleted=True)


def registered_address(app: Any, space_id: str) -> str | None:
    """The address the organization registry gives to applicants; raise when it cannot be read."""

    registry = app.org_request_admission.org_registry_claim()
    if registry is None:
        raise RuntimeError("the organization registry is not configured")
    return registry.get_join_address(space_id, timeout=_REMOTE_SECONDS)


def still_named(app: Any, space_id: str, mailbox_id: str) -> bool | None:
    """Whether the registry or the directory names the mailbox; None when its organization is deleted.

    A directory that names no mailbox does not name another one, so ours stays.
    Raise when either cannot be read. That includes an organization that is not
    listed: it may be damaged or still being joined.
    """

    from ...directory import space_state_details
    from ..policy import published_mailbox

    fs = app._orgfs_runtime.facade
    if all(space.space_id != space_id for space in fs.spaces()):
        raise ValueError("The organization is not loaded.")
    if space_state_details(fs, space_id, org=space_id)[0] == "deleted":
        return None
    registered = registered_address(app, space_id)
    if registered is not None and decode_address_v2(registered).mailbox_id == mailbox_id:
        return True
    published = published_mailbox(fs, space_id, strict=True)
    return published is None or published[1] == mailbox_id


def release_replaced(
    app: Any, org: str, space_id: str, mailbox_id: str, emptied_at_ms: int, *,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Release a replaced mailbox of ours, after the poll begun at ``emptied_at_ms`` left nothing to do in it.

    It stays while the registry names it, when the directory names it again, and
    when either cannot be read.
    """

    from ..policy import policy_operation_lock, published_mailbox

    due = getattr(app, "_replaced_due", None)
    if due is None:
        due = app._replaced_due = {}
    now = clock()
    if now < due.get(mailbox_id, now):
        return
    due[mailbox_id] = now + _REPLACED_RETRY_SECONDS
    home = Path(app.mobe_home)
    try:
        registered = registered_address(app, space_id)
        if registered is not None and decode_address_v2(registered).mailbox_id == mailbox_id:
            return
        with policy_operation_lock(home, org, timeout=0.0):
            published = published_mailbox(app._orgfs_runtime.facade, space_id, strict=True)
            if published is not None and published[1] != mailbox_id:
                with mailbox_space_lock(home, space_id, timeout=_LOCK_SECONDS):
                    if not releasing(home, mailbox_id):
                        _mark(home, space_id, mailbox_id, emptied_at_ms=emptied_at_ms)
    except Exception as error:  # noqa: BLE001
        _release_failed(app._log, error)


def _idle_since(home: Path, space_id: str, row: Any) -> int:
    box = invitation_box(home, space_id)
    if box is None or box.address.mailbox_id != row.mailbox_id:
        return row.created_at_ms
    return max([row.created_at_ms, *(expiry for expiry, _ in box.grants.values())])


def _settle_records(home: Path, space_id: str, mailbox_id: str, now_ms: int) -> None:
    """Settle only records that still refer to the mailbox being closed. Hold the space lock."""

    box = invitation_box(home, space_id)
    if box and box.address.mailbox_id == mailbox_id:
        if box.closed_removals:
            box.grants.clear()
            box.closed_for.clear()
            box.save(home)
        else:
            _path(home, space_id).unlink(missing_ok=True)
    public = read_private_mailbox(home, space_id)
    if public and public["mailboxId"] == mailbox_id and public["state"] != "closed":
        write_private_mailbox(
            home, org=public["org"], space_id=space_id, issuer=public["issuer"], mailbox_id=mailbox_id,
            state="closed", now_ms=now_ms,
        )
    _marker_path(home, mailbox_id).unlink(missing_ok=True)


def _settle(home: Path, space_id: str, mailbox_id: str, now_ms: int) -> None:
    with mailbox_space_lock(home, space_id, timeout=_LOCK_SECONDS):
        _settle_records(home, space_id, mailbox_id, now_ms)


def forget_closed_mailbox(home: Path, ports: RequestMailboxPorts, space_id: str, mailbox_id: str) -> None:
    """Drop the local records of a mailbox the issuer has closed, with the invitations that point at it.

    The credential goes last: while it is held, a later pass finishes a cleanup that failed.
    """

    _settle(home, space_id, mailbox_id, 0)
    ports.mailbox.forget_mailbox_capability(mailbox_id)


def _release(
    home: Path, ports: RequestMailboxPorts, space_id: str, row: Any, idle_ms: int, now_ms: int,
) -> str | None:
    """Release one mailbox and return the event to log, None when it is in use again."""

    with mailbox_space_lock(home, space_id, timeout=_LOCK_SECONDS):
        if not releasing(home, row.mailbox_id):
            if not row.org_id.startswith(INVITE_PREFIX) or now_ms - _idle_since(home, space_id, row) < idle_ms:
                return None
            _mark(home, space_id, row.mailbox_id)
    lock = mailbox_space_lock(home, space_id, timeout=_LOCK_SECONDS)
    event = _close_marked(home, ports, space_id, row.mailbox_id, lock)
    if event is not None:
        _settle(home, space_id, row.mailbox_id, now_ms)
    return event


def _close_remote(ports: RequestMailboxPorts, mailbox_id: str) -> str:
    """Close at the issuer, or drop a public mailbox whose credential it refuses; return the event to log."""

    event = _CLOSED
    try:
        ports.mailbox.close_mailbox(mailbox_id, timeout=_REMOTE_SECONDS)
    except MailboxError as error:
        if not mailbox_is_gone(error):
            if not credential_is_refused(error) or not _is_public(ports, mailbox_id):
                raise
            event = _DROPPED
        ports.mailbox.forget_mailbox_capability(mailbox_id)
    return event


def _close_marked(
    home: Path, ports: RequestMailboxPorts, space_id: str, mailbox_id: str, lock: AbstractContextManager[None],
    running: Callable[[], bool] = lambda: True,
) -> str | None:
    """Close a marked mailbox and return the event to log, None when it is served again or the worker stops.

    ``lock`` is its space lock. A public mailbox takes no requests while it is
    marked. When it is still named, was not found empty just now, or cannot be
    checked or closed, its marker is therefore removed, and it must be found empty
    again. The marker stays when the organization is deleted, and when it cannot
    be read, since it may be the marker of a deletion.
    """

    unchecked = ports.still_named is None
    if not unchecked:
        with suppress(MailboxStoreError):
            unchecked = _marked_by_deletion(home, mailbox_id)
    if unchecked or not _is_public(ports, mailbox_id):
        return _close_remote(ports, mailbox_id) if running() else None
    failure = None
    try:
        named = ports.still_named(space_id, mailbox_id)
        if named is False and _emptied_just_now(home, mailbox_id):
            return _close_remote(ports, mailbox_id) if running() else None
    except Exception as error:  # noqa: BLE001
        named, failure = True, error
    if named is None:
        return _close_remote(ports, mailbox_id) if running() else None
    with lock:
        deleted = _marked_by_deletion(home, mailbox_id)
        if not deleted:
            _marker_path(home, mailbox_id).unlink(missing_ok=True)
    if failure is not None:
        raise failure
    return _close_remote(ports, mailbox_id) if deleted and running() else None


def _is_public(ports: RequestMailboxPorts, mailbox_id: str) -> bool:
    return any(
        row.mailbox_id == mailbox_id and not row.org_id.startswith(INVITE_PREFIX)
        for row in ports.mailbox.local_mailboxes()
    )


def _release_failed(log: Callable[..., None], error: Exception) -> None:
    phase, reason = mailbox_failure_cause(error)
    log("warn", "org", "org.mailbox.release_failed", phase=phase, reason=reason)


def _warn_unmatched_marker(log: Callable[..., None], now: float) -> None:
    """Warn at most hourly across worker restarts in the same daemon."""

    global _unmatched_warning_due
    with _unmatched_warning_lock:
        if now < _unmatched_warning_due:
            return
        _unmatched_warning_due = now + _UPKEEP_INTERVAL_SECONDS
    log("warn", "org", "org.mailbox.release_failed", phase="local-state", reason="marker-unmatched")


def _backoff(previous: float) -> float:
    return min(_UPKEEP_INTERVAL_SECONDS, max(_RELEASE_RETRY_SECONDS, 2 * previous))


def reclaim_one(home: Path, ports: RequestMailboxPorts, log: Callable[..., None], now_ms: int) -> bool:
    """Free one mailbox for a refused create; leave unmatched marker retries to upkeep."""

    try:
        marks, unreadable = _markers(home)
        held = ports.mailbox.local_mailboxes()
        marks.update(_recover_markers(home, unreadable, held).values())
        for mailbox_id in marks.keys() - {row.mailbox_id for row in held}:
            _settle(home, marks[mailbox_id], mailbox_id, now_ms)
        waiting = []
        for row in held:
            marked = row.mailbox_id in marks
            if not marked and not row.org_id.startswith(INVITE_PREFIX):
                continue
            space_id = row.org_id.removeprefix(INVITE_PREFIX)
            try:
                since = 0 if marked else _idle_since(home, space_id, row)
            except MailboxStoreError as error:
                _release_failed(log, error)
                continue
            if marked or now_ms - since >= HOUR_MS:
                waiting.append((marked, since, space_id, row))
        waiting.sort(key=lambda item: item[:2])
        for _marked, _since, space_id, row in waiting[:_RECLAIM_LIMIT]:
            try:
                event = _release(home, ports, space_id, row, HOUR_MS, now_ms)
            except (MailboxStoreError, MailboxUnauthorized, MailboxNotFound) as error:
                _release_failed(log, error)
                continue
            if event is not None:
                log("info", "org", event, count=1)
            if event == _CLOSED:
                return True
    except Exception as error:  # noqa: BLE001
        _release_failed(log, error)
    return False


class _ReleaseLockBusy(Exception):
    """A space lock was contended; its mailbox can be tried again soon."""


@contextmanager
def _upkeep_space_lock(home: Path, space_id: str) -> Iterator[None]:
    """Perform only one lock attempt, both in process and at the file lock."""

    with ExitStack() as stack:
        try:
            stack.enter_context(mailbox_space_lock(home, space_id, timeout=0.0))
        except MailboxStoreError as error:
            if error.__cause__ is None or isinstance(error.__cause__, FileLockBusy):
                raise _ReleaseLockBusy from None
            raise
        yield


def _background_release(
    home: Path, ports: RequestMailboxPorts, space_id: str, mailbox_id: str, idle: LocalMailbox | None,
    now_ms: int, running: Callable[[], bool],
) -> str | None:
    with _upkeep_space_lock(home, space_id):
        if not releasing(home, mailbox_id):
            if idle is None or now_ms - _idle_since(home, space_id, idle) < DAY_MS:
                return None
            _mark(home, space_id, mailbox_id)
    if not running():
        return None
    try:
        event = _close_marked(home, ports, space_id, mailbox_id, _upkeep_space_lock(home, space_id), running)
    except MailboxCapabilityMissing as error:
        if error.detail != "capability-missing":
            raise
        event = _CLOSED
    if event is None or not running():
        return None
    with _upkeep_space_lock(home, space_id):
        _settle_records(home, space_id, mailbox_id, now_ms)
    return event


def _idle_releases(
    home: Path, held: tuple[LocalMailbox, ...], log: Callable[..., None], marks: dict[str, str], now_ms: int,
) -> dict[str, LocalMailbox]:
    eligible = []
    for row in held:
        if row.mailbox_id in marks or not row.org_id.startswith(INVITE_PREFIX):
            continue
        try:
            since = _idle_since(home, row.org_id.removeprefix(INVITE_PREFIX), row)
        except MailboxStoreError as error:
            _release_failed(log, error)
            continue
        if now_ms - since >= DAY_MS:
            eligible.append((since, row))
    eligible.sort(key=lambda candidate: candidate[0])
    return {row.mailbox_id: row for _, row in eligible[:_SWEEP_LIMIT]}


def mailbox_upkeep(
    home: Path, ports: RequestMailboxPorts, log: Callable[..., None], *,
    now_ms: Callable[[], int] = lambda: int(time.time() * 1000), running: Callable[[], bool] = lambda: True,
    clock: Callable[[], float] = time.monotonic,
) -> Callable[[], float | None]:
    """Run one close after each poll round and return when the next is due.

    The wait per round is bounded by one registry and one issuer call (five
    seconds each). The space-lock attempts are nonblocking, and neither call
    holds a space lock. The hourly scan has its own quota for newly idle invitation
    mailboxes. When both queues are ready, alternate between them. Keep a
    recovered binding until settlement, since closing can drop its capability
    before the local space lock is available.
    """

    idle_due = 0.0
    idle: dict[str, LocalMailbox] = {}
    retry: dict[str, tuple[float, float]] = {}
    marker_retry: dict[Path, tuple[float, float]] = {}
    recovered: dict[Path, tuple[str, str]] = {}
    prefer_idle = True

    def sweep() -> float | None:
        nonlocal idle_due, idle, prefer_idle
        if not running():
            return None
        now = clock()
        deferred = {path for path, (due, _) in marker_retry.items() if now < due}
        marks, unreadable = _markers(home, deferred)
        for path in recovered.keys() - unreadable:
            del recovered[path]
        unreadable_due = unreadable - deferred - recovered.keys()
        scan_idle = now >= idle_due
        held = None
        if scan_idle or unreadable_due:
            try:
                held = ports.mailbox.local_mailboxes()
            except Exception as error:  # noqa: BLE001
                if scan_idle and not unreadable_due:
                    _release_failed(log, error)
        if unreadable_due and held:
            recovered.update(_recover_markers(home, unreadable_due, held))
        marks.update(recovered.values())
        unmatched = unreadable_due - recovered.keys()
        for path in marker_retry.keys() - ((unreadable & deferred) | unmatched):
            del marker_retry[path]
        if unmatched:
            _warn_unmatched_marker(log, now)
            for path in unmatched:
                delay = _backoff(marker_retry.get(path, (0.0, 0.0))[1])
                marker_retry[path] = (clock() + delay, delay)
        if scan_idle:
            idle_due = now + _UPKEEP_INTERVAL_SECONDS
            if held is not None:
                try:
                    idle = _idle_releases(home, held, log, marks, now_ms())
                except Exception as error:  # noqa: BLE001
                    _release_failed(log, error)
        for mailbox_id in idle.keys() & marks.keys():
            del idle[mailbox_id]
        for mailbox_id in retry.keys() - (marks.keys() | idle.keys()):
            del retry[mailbox_id]

        marked_id = next((key for key in marks if retry.get(key, (0.0, 0.0))[0] <= now), None)
        idle_id = next((key for key in idle if retry.get(key, (0.0, 0.0))[0] <= now), None)
        mailbox_id = (idle_id or marked_id) if prefer_idle else (marked_id or idle_id)
        if mailbox_id is not None:
            row = idle.pop(mailbox_id, None)
            prefer_idle = row is None
            space_id = marks[mailbox_id] if row is None else row.org_id.removeprefix(INVITE_PREFIX)
            _, previous = retry.pop(mailbox_id, (0.0, 0.0))
            try:
                event = _background_release(home, ports, space_id, mailbox_id, row, now_ms(), running)
                if event is not None:
                    log("info", "org", event, count=1)
            except _ReleaseLockBusy:
                if row is not None:
                    idle[mailbox_id] = row
                retry[mailbox_id] = (clock() + _LOCK_RETRY_SECONDS, previous)
            except Exception as error:  # noqa: BLE001
                delay = _backoff(previous)
                retry[mailbox_id] = (clock() + delay, delay)
                _release_failed(log, error)
            if releasing(home, mailbox_id):
                marks[mailbox_id] = space_id
            else:
                marks.pop(mailbox_id, None)

        next_due = min((retry.get(key, (now, 0.0))[0] for key in marks.keys() | idle.keys()), default=idle_due)
        unreadable_due_at = min((due for due, _ in marker_retry.values()), default=idle_due)
        return max(0.0, min(next_due, unreadable_due_at, idle_due) - clock())

    return sweep


def maintain_public_address(
    app: Any, org: str, closed_mailbox: str | None, *, clock: Callable[[], float] = time.monotonic,
) -> None:
    """Replace a public mailbox that is closed or refuses our credential, and keep the registry on the current address.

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


def owner_matches(app: Any, space_owner: object) -> bool:
    if not isinstance(space_owner, str) or not space_owner:
        return False
    bare = space_owner.removeprefix("user:")
    candidates: set[str] = set()
    owner = getattr(app, "owner", None)
    if isinstance(owner, str) and owner:
        candidates.add(owner.removeprefix("user:"))
    user_id = getattr(app, "user_id", None)
    if isinstance(user_id, str) and user_id:
        candidates.add(user_id if user_id.startswith("u.") else f"u.{user_id}")
    return bare in candidates


def _is_sole_authority(app: Any, fs: Any, root: str) -> bool:
    """Whether no other device can receive requests; raise when the policy cannot be read."""

    from ...authorities import read_policy
    from ...binding import OrgFsError

    try:
        policy, _ = read_policy(fs, fs.space_meta(root)["aclSpaceId"])
    except OrgFsError as error:
        if error.code != "unknown-doc":
            raise
        return True
    return policy.authorities == (app.node_id,)


def may_rebuild(app: Any, home: Path, fs: Any, space_id: str, root: str, published_id: str) -> bool:
    """Whether an unusable published mailbox may be replaced: it was ours, or nobody else can receive.

    Raise when anything this depends on cannot be read.
    """

    try:
        private = read_private_mailbox(home, space_id)
    except MailboxStoreError:
        private = None
    return (
        private is not None and private["mailboxId"] == published_id
        or app._request_mailbox_ports.mailbox.holds_mailbox(published_id)
        or _is_sole_authority(app, fs, root)
    )


def _needs_mailbox(app: Any, home: Path, fs: Any, space_id: str, root: str) -> ScannedMailbox | None:
    """Apply the rebuild rule to one organization and return what the scan saw, None to leave it alone.

    Raise when anything the rule depends on cannot be read.
    """

    from ..policy import published_mailbox

    ref = published_mailbox(fs, space_id)
    if ref is None:
        return ScannedMailbox(None)
    try:
        private = read_private_mailbox(home, space_id)
    except MailboxStoreError:
        private = None
    held = app._request_mailbox_ports.mailbox.holds_mailbox(ref[1])
    if (
        held and private is not None and (private["issuer"], private["mailboxId"]) == ref
        and private["state"] == "active" and not releasing(home, ref[1])
    ):
        return None
    return ScannedMailbox(ref[1]) if may_rebuild(app, home, fs, space_id, root, ref[1]) else None


def _backfill_candidates(
    app: Any,
    capped: set[str],
    is_live_authority: Callable[[str], bool] | None,
) -> list[tuple[str, str, ScannedMailbox]]:
    from ...authorities.login import waiting
    from ...create.sub_org import effective_tailnet_id
    from .polling import accepts_invitations

    runtime = getattr(app, "_orgfs_runtime", None)
    fs = getattr(runtime, "facade", None) if runtime is not None else None
    home = getattr(app, "mobe_home", None)
    if fs is None or not home:
        return []
    home_path = Path(home)
    waiting_ids = set(waiting(app))
    found: list[tuple[str, str, ScannedMailbox]] = []
    try:
        spaces = sorted(fs.spaces(), key=lambda item: item.space_id)
    except Exception:  # noqa: BLE001
        return []
    for space in spaces:
        space_id = space.space_id
        if space_id in capped or space_id in waiting_ids:
            continue
        org = org_from_space_name(space.name, space_id=space_id)
        if org is None or not owner_matches(app, getattr(space, "owner", None)):
            continue
        if not accepts_invitations(fs, space_id):
            continue
        try:
            root = effective_tailnet_id(fs, home_path, org, space_id=space_id)
            scanned = _needs_mailbox(app, home_path, fs, space_id, root)
        except Exception:  # noqa: BLE001
            continue
        if scanned is None or is_live_authority is not None and not is_live_authority(root):
            continue
        found.append((space_id, org, scanned))
    return found


def mailbox_backfill(
    app: Any,
    *,
    clock: Callable[[], float] = time.monotonic,
    rng: Any = random,
    running: Callable[[], bool] = lambda: True,
    is_live_authority: Callable[[str], bool] | None = None,
) -> Callable[[], float | None]:
    """Open missing request mailboxes for existing owned organizations one at a time."""

    account_due = clock() + rng.uniform(_BACKFILL_FIRST_MIN, _BACKFILL_FIRST_MAX)
    per_org_retry: dict[str, tuple[float, float]] = {}
    capped: dict[str, float] = {}

    def step() -> float | None:
        nonlocal account_due
        if not running() or getattr(app, "network_isolated", False):
            return None
        admission = getattr(app, "org_request_admission", None)
        if admission is None:
            return None
        now = clock()
        if now < account_due:
            return max(0.0, account_due - now)
        candidates = _backfill_candidates(app, {sid for sid, due in capped.items() if due > now}, is_live_authority)
        candidate_ids = {space_id for space_id, *_ in candidates}
        for space_id in per_org_retry.keys() - candidate_ids:
            del per_org_retry[space_id]
        ready = next(
            (candidate for candidate in candidates if per_org_retry.get(candidate[0], (0.0, 0.0))[0] <= now),
            None,
        )
        if ready is None:
            rescan_due = now + rng.uniform(_BACKFILL_RESCAN_MIN, _BACKFILL_RESCAN_MAX)
            if candidates:
                next_org = min(per_org_retry[sid][0] for sid, *_ in candidates)
                account_due = min(next_org, rescan_due)
            else:
                account_due = rescan_due
            return max(0.0, account_due - now)
        space_id, org, scanned = ready
        capped.pop(space_id, None)
        try:
            opened = admission.open_mailbox(org, scanned=scanned)
            per_org_retry.pop(space_id, None)
            gap = (_BACKFILL_GAP_MIN, _BACKFILL_GAP_MAX) if opened else (_BACKFILL_RESCAN_MIN, _BACKFILL_RESCAN_MAX)
            account_due = clock() + rng.uniform(*gap)
        except Exception as error:  # noqa: BLE001
            code = getattr(error, "code", None)
            if code == ipc_errors.ORG_MAILBOX_LIMIT_REACHED:
                capped[space_id] = clock() + rng.uniform(_BACKFILL_CAPPED_MIN, _BACKFILL_CAPPED_MAX)
                per_org_retry.pop(space_id, None)
                account_due = clock() + rng.uniform(_BACKFILL_GAP_MIN, _BACKFILL_GAP_MAX)
            elif code == ipc_errors.RATE_LIMITED:
                data = getattr(error, "data", None)
                retry_ms = data.get("retryAfterMs") if isinstance(data, Mapping) else None
                wait_s = (
                    retry_ms / 1000.0
                    if type(retry_ms) is int and retry_ms > 0
                    else _BACKFILL_RESCAN_MIN
                )
                account_due = clock() + wait_s + rng.uniform(_BACKFILL_JITTER_MIN, _BACKFILL_JITTER_MAX)
            else:
                _, previous = per_org_retry.get(space_id, (0.0, 0.0))
                delay = _backoff(previous)
                per_org_retry[space_id] = (clock() + delay, delay)
                account_due = clock() + rng.uniform(_BACKFILL_RESCAN_MIN, _BACKFILL_RESCAN_MAX)
                app._log("warn", "org", "org.mailbox.backfill_failed", errorClass=type(error).__name__)
        return max(0.0, account_due - clock())

    return step
