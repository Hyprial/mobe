# Decision record (P2 BetterAuth mailbox authority durable store, 2026-12-09):
# - Plaintext mailbox capabilities never enter this store; they are kept
#   exclusively inside the credentials-side ``OrgRequestMailboxPort``.
# - This store holds only local mailbox binding metadata (spaceId -> org,
#   issuer, mailboxId, state, cursor), durable per-requestId crash-recovery
#   records, operationId-keyed outer invite issuance state, and the rolling 24h
#   approval quota ledger under ``<MOBE_HOME>/state/org/request-mailbox/``
#   (0o700 dirs, 0o600 atomic JSON).
# - A mailbox record saved before its directory commit names the published
#   mailbox it replaces (optional ``replaces``), so an interrupted commit is
#   told apart from a mailbox another device published since (2026-12-24).
#   The field is dropped once the directory publishes the saved mailbox.
# - All locks are bounded and release in-process refcounts on timeout.
"""Private authority-side durable state for BetterAuth org-join mailboxes."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
import hashlib
import json
from pathlib import Path
import threading
from typing import Any

from mobe.kernel import FileLockBusy, ProcessFileLock, atomic_json_write, fsync_directory

_STORE_VERSION = 1
REPLY_BINDING_VERSION = 2
_LOCK_TIMEOUT_SECONDS = 15.0
_WINDOW_24H_MS = 86_400_000
_LOCK_GUARD = threading.Lock()
_LOCK_TABLE: dict[str, list[Any]] = {}


class MailboxStoreError(RuntimeError):
    """Private mailbox state is unreadable, corrupt, or lock-contended."""


def _root(home: Path) -> Path:
    return Path(home) / "state" / "org" / "request-mailbox"


def _digest(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()


def deterministic_operation_id(space_id: str, mailbox_id: str, request_id: str) -> str:
    return "mbxop-" + _digest(space_id, mailbox_id, request_id)[:40]


@contextmanager
def mailbox_space_lock(
    home: Path, space_id: str, *, timeout: float | None = None
) -> Iterator[None]:
    """Serialize local mailbox state transitions for one org space."""

    wait_seconds = _LOCK_TIMEOUT_SECONDS if timeout is None else timeout
    key = f"{Path(home)}:{space_id}"
    with _LOCK_GUARD:
        entry = _LOCK_TABLE.get(key)
        if entry is None:
            entry = [threading.Lock(), 0]
            _LOCK_TABLE[key] = entry
        entry[1] += 1
        lock: threading.Lock = entry[0]
    acquired = False
    try:
        acquired = lock.acquire(timeout=wait_seconds)
        if not acquired:
            raise MailboxStoreError("mailbox lock timed out")
        locks_dir = _root(home) / "locks"
        with ExitStack() as file_lock:
            try:
                locks_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                flock = file_lock.enter_context(ProcessFileLock(locks_dir / f"space-{_digest(space_id)}.lock"))
                flock.acquire(timeout=wait_seconds)
            except (FileLockBusy, OSError, TimeoutError) as error:
                raise MailboxStoreError("mailbox file lock unavailable") from error
            yield
    finally:
        if acquired:
            lock.release()
        with _LOCK_GUARD:
            entry[1] -= 1
            if entry[1] == 0 and _LOCK_TABLE.get(key) is entry:
                del _LOCK_TABLE[key]


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise MailboxStoreError("private mailbox record unreadable") from error
    if not isinstance(data, dict):
        raise MailboxStoreError("private mailbox record must be an object")
    return data


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_json_write(path, dict(payload))
        fsync_directory(path.parent)
    except OSError as error:
        raise MailboxStoreError("private mailbox record write failed") from error


def _mailbox_path(home: Path, space_id: str) -> Path:
    return _root(home) / "mailboxes" / f"{_digest(space_id)}.json"


def _request_path(home: Path, space_id: str, mailbox_id: str, request_id: str) -> Path:
    return _root(home) / "requests" / f"{_digest(space_id, mailbox_id, request_id)}.json"


def _quota_path(home: Path, space_id: str) -> Path:
    return _root(home) / "quotas" / f"{_digest(space_id)}.json"


def _issuance_path(home: Path, space_id: str, operation_id: str) -> Path:
    return _root(home) / "issuances" / f"{_digest(space_id, operation_id)}.json"


def read_private_mailbox(home: Path, space_id: str) -> dict[str, Any] | None:
    data = _read_json(_mailbox_path(home, space_id))
    if data is None:
        return None
    if (
        data.get("version") != _STORE_VERSION
        or data.get("spaceId") != space_id
        or data.get("state") not in {"active", "closing", "closed"}
        or not isinstance(data.get("mailboxId"), str)
        or not isinstance(data.get("issuer"), str)
        or "capability" in data
    ):
        raise MailboxStoreError("private mailbox record schema invalid")
    return data


def write_private_mailbox(
    home: Path,
    *,
    org: str,
    space_id: str,
    issuer: str,
    mailbox_id: str,
    state: str,
    now_ms: int,
    cursor: str | None = None,
    replaces: str | None = None,
) -> dict[str, Any]:
    record = {
        "version": _STORE_VERSION,
        "org": org,
        "spaceId": space_id,
        "issuer": issuer,
        "mailboxId": mailbox_id,
        "state": state,
        "cursor": cursor,
        "updatedAtMs": now_ms,
        **({"replaces": replaces} if replaces is not None else {}),
    }
    _write_json(_mailbox_path(home, space_id), record)
    return record


def forget_replaced_mailbox(home: Path, space_id: str, published_id: str) -> None:
    """Drop ``replaces`` once the directory publishes the saved mailbox."""

    with mailbox_space_lock(home, space_id):
        saved = read_private_mailbox(home, space_id)
        if saved is not None and saved["mailboxId"] == published_id and "replaces" in saved:
            _write_json(_mailbox_path(home, space_id), {key: saved[key] for key in saved if key != "replaces"})


def read_request_record(
    home: Path, space_id: str, mailbox_id: str, request_id: str
) -> dict[str, Any] | None:
    data = _read_json(_request_path(home, space_id, mailbox_id, request_id))
    if data is None:
        return None
    if (
        data.get("version") != _STORE_VERSION
        or data.get("spaceId") != space_id
        or data.get("mailboxId") != mailbox_id
        or data.get("requestId") != request_id
        or data.get("state") not in {"issuing", "issued", "rejected", "replied"}
    ):
        raise MailboxStoreError("private request ledger record invalid")
    return data


def write_request_record(home: Path, record: Mapping[str, Any]) -> dict[str, Any]:
    payload = {"version": _STORE_VERSION, **dict(record)}
    path = _request_path(
        home,
        str(payload["spaceId"]),
        str(payload["mailboxId"]),
        str(payload["requestId"]),
    )
    _write_json(path, payload)
    return payload


def _prune_quota_entries(entries: list[dict[str, Any]], now_ms: int) -> list[dict[str, Any]]:
    cutoff = now_ms - _WINDOW_24H_MS
    return sorted(
        (
            row
            for row in entries
            if isinstance(row, dict)
            and isinstance(row.get("approvedAtMs"), int)
            and not isinstance(row.get("approvedAtMs"), bool)
            and isinstance(row.get("requestId"), str)
            and row["approvedAtMs"] > cutoff
        ),
        key=lambda row: row["approvedAtMs"],
    )


def check_24h_quota(
    home: Path, space_id: str, *, now_ms: int, limit: int
) -> tuple[bool, int | None]:
    """Return ``(allowed, retry_after_ms)`` for the rolling 24h approval window."""

    data = _read_json(_quota_path(home, space_id))
    raw_entries = data.get("entries") if isinstance(data, dict) else []
    if not isinstance(raw_entries, list):
        raise MailboxStoreError("private quota ledger invalid")
    active = _prune_quota_entries(raw_entries, now_ms)
    if limit <= 0:
        return False, _WINDOW_24H_MS
    if len(active) < limit:
        return True, None
    oldest_ms = int(active[0]["approvedAtMs"])
    retry_after = max(1, (oldest_ms + _WINDOW_24H_MS) - now_ms)
    return False, retry_after


def record_24h_approval(
    home: Path, space_id: str, *, request_id: str, now_ms: int
) -> None:
    """Idempotently record one approved issuance in the rolling 24h ledger."""

    data = _read_json(_quota_path(home, space_id))
    raw_entries = data.get("entries") if isinstance(data, dict) else []
    if not isinstance(raw_entries, list):
        raise MailboxStoreError("private quota ledger invalid")
    active = _prune_quota_entries(raw_entries, now_ms)
    if any(row["requestId"] == request_id for row in active):
        return
    active.append({"requestId": request_id, "approvedAtMs": now_ms})
    _write_json(
        _quota_path(home, space_id),
        {"version": _STORE_VERSION, "spaceId": space_id, "entries": active},
    )


def read_issuance_state(
    home: Path, space_id: str, operation_id: str
) -> dict[str, Any] | None:
    data = _read_json(_issuance_path(home, space_id, operation_id))
    if data is None:
        return None
    if (
        data.get("version") != _STORE_VERSION
        or data.get("spaceId") != space_id
        or data.get("operationId") != operation_id
        or not isinstance(data.get("token"), str)
        or not data["token"]
        or not isinstance(data.get("tokenDigest"), str)
        or not data["tokenDigest"]
        or type(data.get("expiresAtMs")) is not int
    ):
        raise MailboxStoreError("private issuance record invalid")
    return data


def existing_seat_issuances(home: Path, space_id: str, tailnet_id: str | None, owner: str | None = None) -> Iterator[dict[str, Any]]:
    for path in sorted((_root(home) / "issuances").glob("*.json")):
        row = _read_json(path)
        if row is None or row.get("seatVersion") is None or row.get("spaceId") != space_id:
            continue
        if (tailnet_id is not None and row.get("tailnetId") != tailnet_id) or (owner is not None and row.get("preferredUsername") != owner):
            continue
        operation = row.get("operationId")
        seat = row["seatVersion"]
        if (
            not isinstance(operation, str) or _issuance_path(home, space_id, operation) != path
            or not isinstance(seat, dict) or seat.get("spaceId") != space_id
            or seat.get("sub") != row.get("sub") or seat.get("principal") != "user:" + str(row.get("preferredUsername"))
            or seat.get("aclSpaceId") != row.get("aclSpaceId")
        ):
            raise MailboxStoreError("private seat issuance record invalid")
        checked = read_issuance_state(home, space_id, operation)
        if checked is None:
            raise MailboxStoreError("private seat issuance record disappeared")
        yield checked


def matches_invitation_issuance(home: Path, row: dict[str, str]) -> bool:
    saved = read_issuance_state(home, row["spaceId"], row["generation"])
    if saved is None:
        return "boundSubject" not in row
    return (
        saved.get("inviteStored") is True and saved.get("storedInviteId") == row["inviteId"]
        and saved.get("tailnetId") == row["tailnetId"] and saved.get("sub") == row.get("boundSubject")
        and saved.get("preferredUsername") == row["owner"] and saved.get("devicePublicKey") == row["peer"]
    )


def write_issuance_state(home: Path, record: Mapping[str, Any]) -> dict[str, Any]:
    payload = {"version": _STORE_VERSION, **dict(record)}
    _write_json(
        _issuance_path(home, str(payload["spaceId"]), str(payload["operationId"])),
        payload,
    )
    return payload


__all__ = [
    "MailboxStoreError",
    "check_24h_quota",
    "deterministic_operation_id",
    "existing_seat_issuances",
    "forget_replaced_mailbox",
    "mailbox_space_lock",
    "matches_invitation_issuance",
    "read_issuance_state",
    "read_private_mailbox",
    "read_request_record",
    "record_24h_approval",
    "write_issuance_state",
    "write_private_mailbox",
    "write_request_record",
]
