# Decision notes (authority-side OrgFS admission and description exchange):
# - Lives alongside serve_org_admission in the app layer to satisfy M2/M7
#   module boundaries and avoid adding a new daemon resident inventory file.
# - Shares one active org parent-chain walker (_walk_active_org_chain) between
#   _admission_scope and admit_org_member, and one idempotent two-space CAS
#   commit path (_apply_redemption_writes) between first write and retry.
# - Executes purely against local OrgFS state, the committed authority org cell,
#   and a durable per-(spaceId, inviteId) record under
#   <MOBE_HOME>/state/org/member-admit/. Never issues sidecar membership_request
#   calls and never dispatches into OrgCellActor mailboxes.
# - Acquires per-(spaceId, inviteId) then per-(spaceId, uid) locks in fixed
#   total order (in-process then ProcessFileLock).
# - Authority org cell lookup is fail-closed: closed/unavailable cell runtime,
#   missing or retired target/ancestor authority org cell, or corrupt
#   org.members returns AUTHORITY_UNREACHABLE. Never treats an unreadable or
#   absent cell as no-conflict.
# - Internal NO_WRITE_* codes are returned to invitation reconciliation ONLY
#   when no prior durable authority record exists for (spaceId, inviteId) AND
#   zero OrgFS/record writes have occurred on a deterministic business
#   rejection; any historical record, post-record write failure, unreadable
#   target/ancestor, or protocol error returns the plain code (fail closed).
"""Authenticated fixed-authority OrgFS description exchange and member admission."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import threading
from typing import Any

from mobe.core.app.application.messaging.notifications import member_joined
from mobe.core.domain.cells.kinds.org.interface import read_org_name
from mobe.core.edge.adapters.storage.replicated_spaces.interface import OrgFsError
from mobe.core.runtime.ports import SpaceAdmissionSnapshot, SpaceMember
from mobe.identity import (
    ORG_META_DOC,
    IdentityRecordError,
    normalize_issuer,
    org_from_space_name,
    org_space_name,
    read_home_binding,
)
from mobe.kernel import (
    FileLockBusy,
    ProcessFileLock,
    atomic_json_write,
    canonical_user_uri,
    fsync_directory,
    is_user_id_segment,
    keyed_cell_id,
)

_RECORD_VERSION = 1
_DECISION_VERSION = 2
_MAX_FIELD_LEN = 1024
_FILE_LOCK_TIMEOUT_SECONDS = 15.0
_LEFT_ORGS_RELPATH = "state/tailcat/left-orgs.json"
_DIRECTORY_MODE = "rw"
_ACL_MODE = "ro"
_RELEASABLE_BUSINESS_CODES = {
    "AUTHORITY_REQUIRED": "NO_WRITE_AUTHORITY_REQUIRED",
    "INVITE_INVALID": "NO_WRITE_INVITE_INVALID",
    "MEMBER_CONFLICT": "NO_WRITE_MEMBER_CONFLICT",
    "ORG_ACTION_NOT_AUTHORIZED": "NO_WRITE_ORG_ACTION_NOT_AUTHORIZED",
}
_RECORD_KEYS = frozenset({
    "version", "tailnetId", "spaceId", "aclSpaceId", "inviteId", "peer", "deviceId", "uid",
    "dirExpected", "dirAddedAt", "aclExpected", "aclAddedAt", "state",
})
_MEMBER_KEYS = frozenset({"principal", "mode", "addedBy", "addedAt", "removedAt"})

_LOCK_TABLE_GUARD = threading.Lock()
_LOCK_TABLE: dict[tuple[str, str, str], list[Any]] = {}
_LAST_TS_GUARD = threading.Lock()
_LAST_TS: datetime | None = None


class _AdmitFailure(Exception):
    """Typed closed-code admission refusal."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _non_empty_trimmed(value: object) -> str | None:
    if isinstance(value, str) and value and value.strip() == value:
        return value
    return None


def _index_org_spaces(
    all_spaces: Any,
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    spaces = {space.space_id: space for space in all_spaces}
    directories: dict[str, list[str]] = {}
    for space in all_spaces:
        if org := org_from_space_name(space.name, space_id=space.space_id):
            directories.setdefault(org, []).append(space.space_id)
    return spaces, directories


def _read_org_meta_strict(fs: Any, space_id: str, *, missing_code: str) -> dict[str, Any]:
    try:
        raw = fs.read_text(space_id, ORG_META_DOC)
        text = raw[0] if isinstance(raw, tuple) else raw
    except OrgFsError as error:
        if error.code == "unknown-doc":
            raise _AdmitFailure(missing_code) from error
        raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error
    except (OSError, ValueError) as error:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error
    try:
        parsed = json.loads(text)
    except ValueError as error:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error
    if not isinstance(parsed, dict):
        raise _AdmitFailure("AUTHORITY_UNREACHABLE")
    return parsed


def _walk_active_org_chain(
    fs: Any,
    spaces: Mapping[str, Any],
    directories: Mapping[str, list[str]],
    start_space: Any,
    *,
    left: set[str] = frozenset(),  # type: ignore[assignment]
) -> tuple[list[tuple[Any, dict[str, Any]]], str]:
    """Walk an active org directory chain from target to root, returning (chain, root_tailnet_id)."""
    chain: list[tuple[Any, dict[str, Any]]] = []
    seen_spaces: set[str] = set()
    seen_orgs: set[str] = set()
    declared_tailnet: str | None = None
    directory = start_space
    expected_owner = start_space.owner

    while True:
        is_target = not chain
        bad_code = "INVITE_INVALID" if is_target else "ORG_ACTION_NOT_AUTHORIZED"
        org = org_from_space_name(directory.name, space_id=directory.space_id)
        if (
            org is None
            or directory.space_id in seen_spaces
            or org in seen_orgs
            or directory.name in seen_orgs
            or directories.get(org) != [directory.space_id]
            or ({org, directory.name} & left)
        ):
            raise _AdmitFailure(bad_code)
        if directory.owner != expected_owner:
            raise _AdmitFailure("AUTHORITY_REQUIRED")
        seen_spaces.add(directory.space_id)
        seen_orgs.update({org, directory.name})

        meta = _read_org_meta_strict(fs, directory.space_id, missing_code=bad_code)
        if meta.get("state") != "active":
            raise _AdmitFailure(bad_code)
        chain.append((directory, meta))

        parent, parent_id, tailnet = (
            meta.get("parent"),
            meta.get("parentSpaceId"),
            meta.get("tailnetId"),
        )
        if parent is None and parent_id is None:
            if tailnet is not None and tailnet != directory.space_id:
                raise _AdmitFailure(bad_code)
            if declared_tailnet not in (None, directory.space_id):
                raise _AdmitFailure("INVITE_INVALID")
            return chain, directory.space_id

        parent_name = _non_empty_trimmed(parent)
        parent_space_id = _non_empty_trimmed(parent_id)
        tailnet_str = _non_empty_trimmed(tailnet)
        if (
            parent_name is None
            or parent_space_id is None
            or tailnet_str is None
            or tailnet_str == directory.space_id
            or declared_tailnet not in (None, tailnet_str)
        ):
            raise _AdmitFailure(bad_code)
        try:
            parent_space_name = org_space_name(parent_name)
        except ValueError as error:
            raise _AdmitFailure("ORG_ACTION_NOT_AUTHORIZED") from error
        parent_org = org_from_space_name(parent_space_name)
        next_space = spaces.get(parent_space_id)
        if (
            parent_org is None
            or next_space is None
            or org_from_space_name(next_space.name, space_id=next_space.space_id) != parent_space_name
            or directories.get(parent_org) != [parent_space_id]
        ):
            raise _AdmitFailure("ORG_ACTION_NOT_AUTHORIZED")
        declared_tailnet = tailnet_str
        directory = next_space


def _admission_scope(fs: Any, space_id: str) -> tuple[str, str, str]:
    """Resolve the committed directory, root Tailnet ID and owner for the target."""
    all_spaces = fs.spaces()
    spaces, directories = _index_org_spaces(all_spaces)
    target = spaces.get(space_id)
    if target is None:
        raise OrgFsError("unknown-space", {"spaceId": space_id})
    matches = [
        space.space_id
        for space in all_spaces
        if org_from_space_name(space.name, space_id=space.space_id)
        and space.owner == target.owner
        and (
            space.space_id == space_id
            or fs.space_meta(space.space_id).get("aclSpaceId") == space_id
        )
    ]
    if len(matches) != 1:
        raise OrgFsError("unknown-space", {"spaceId": space_id})
    directory_id = matches[0]
    try:
        _chain, root_tailnet = _walk_active_org_chain(
            fs, spaces, directories, spaces[directory_id]
        )
    except _AdmitFailure as error:
        raise OrgFsError("invalid-argument", {"reason": "invalid-org-admission-binding"}) from error
    return directory_id, root_tailnet, target.owner


def serve_org_admission(app: Any, tailnet_id: str, space_id: str, requester: str) -> dict[str, object] | None:
    runtime = app._orgfs_runtime
    if runtime is None:
        return None
    try:
        fs = runtime.facade
        scope = _admission_scope(fs, space_id)
        if scope[1] != tailnet_id:
            return None
        raw = runtime.admission_description(space_id, canonical_user_uri(requester))
        return json.loads(raw) if _admission_scope(fs, space_id) == scope else None
    except (OrgFsError, ValueError):
        return None


def _ready_authority(status: dict[str, Any], tailnet_id: str) -> tuple[str, str]:
    rows = status.get("tailnets")
    tables = [row for row in rows if isinstance(row, dict) and row.get("tailnetId") == tailnet_id] if isinstance(rows, list) else []
    if len(tables) == 1 and tables[0].get("closed") is False and tables[0].get("memberReady") is True:
        table = tables[0]
        device_id = table.get("authorityDeviceId")
        members = table.get("members")
        if isinstance(device_id, str) and device_id and isinstance(members, list):
            matches = [row for row in members if isinstance(row, dict) and row.get("deviceId") == device_id]
            if len(matches) == 1 and matches[0].get("state") == "active":
                owner = matches[0].get("owner")
                if isinstance(owner, str):
                    try:
                        return device_id, canonical_user_uri(owner)
                    except ValueError:
                        pass
    raise OrgFsError("unavailable", {"reason": "admission-authority-unavailable"})


def refresh_org_admission(app: Any, directory_id: str, space_id: str) -> SpaceAdmissionSnapshot:
    """Pull a newer description after the caller synchronizes the OrgFS roster."""
    from mobe.core.runtime.ports import Scope

    runtime = app._require_orgfs_runtime()
    fs = runtime.facade
    bound_directory, tailnet_id, owner = scope = _admission_scope(fs, space_id)
    if directory_id != bound_directory:
        raise OrgFsError("unknown-space", {"spaceId": space_id})
    current = fs.read_admission_snapshot(space_id)
    app._start_forwarding_supervisor()
    tailnet = getattr(app, "_tailnet_service", None)
    if tailnet is None:
        raise OrgFsError("unavailable", {"reason": "admission-authority-unavailable"})
    target = tailnet.bind(Scope(local_scope_id=tailnet_id))
    if getattr(app, "_forwarding_supervisor", None) is None and tailnet.status(target).source == "unavailable":
        raise OrgFsError("unavailable", {"reason": "admission-authority-unavailable"})
    reply = tailnet.fetch_admission_description(target, space_id)
    status = tailnet.status(target).to_dict()
    device_id, authority_owner = _ready_authority(status, tailnet_id)
    if (
        reply.get("tailnetId") != tailnet_id
        or reply.get("spaceId") != space_id
        or reply.get("authorityDeviceId") != device_id
        or authority_owner != owner
        or _admission_scope(fs, space_id) != scope
    ):
        raise OrgFsError("not-owner", {"reason": "admission-authority-mismatch"})
    raw = json.dumps(reply.get("description"), separators=(",", ":")).encode()
    return runtime.receive_admission_description(space_id, raw, expected_version=current.version if current else None)


def _valid_field(value: object) -> str:
    text = _non_empty_trimmed(value)
    if text is None or len(text) > _MAX_FIELD_LEN:
        raise _AdmitFailure("BAD_REQUEST")
    return text


def redemption_key(first: str, second: str) -> str:
    return hashlib.sha256(f"{first}\0{second}".encode("utf-8")).hexdigest()


@contextmanager
def _in_process_lock(
    key: tuple[str, str, str], *, timeout: float | None = None
) -> Iterator[None]:
    wait_seconds = _FILE_LOCK_TIMEOUT_SECONDS if timeout is None else timeout
    with _LOCK_TABLE_GUARD:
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
            raise _AdmitFailure("AUTHORITY_UNREACHABLE")
        yield
    finally:
        if acquired:
            lock.release()
        with _LOCK_TABLE_GUARD:
            entry[1] -= 1
            if entry[1] == 0 and _LOCK_TABLE.get(key) is entry:
                del _LOCK_TABLE[key]


@contextmanager
def serialized_redemption(
    home: Path, space_id: str, invite_id: str, principal: str
) -> Iterator[Path]:
    """Acquire invite then member locks in strict total order and yield the record path."""
    invite_key = redemption_key(space_id, invite_id)
    member_key = redemption_key(space_id, principal)
    root = home / "state" / "org" / "member-admit"
    invites_dir, locks_dir = root / "invites", root / "locks"
    try:
        invites_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        locks_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as error:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error

    with _in_process_lock(("invite", space_id, invite_id)):
        with _in_process_lock(("member", space_id, principal)):
            try:
                with ProcessFileLock(locks_dir / f"invite-{invite_key}.lock") as inv_lock:
                    inv_lock.acquire(timeout=_FILE_LOCK_TIMEOUT_SECONDS)
                    with ProcessFileLock(locks_dir / f"member-{member_key}.lock") as mem_lock:
                        mem_lock.acquire(timeout=_FILE_LOCK_TIMEOUT_SECONDS)
                        yield invites_dir / f"{invite_key}.json"
            except (FileLockBusy, OSError, TimeoutError) as error:
                raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error


def _parse_iso_utc(value: object) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError("timestamp must be a non-empty string")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must carry timezone")
    return parsed.astimezone(timezone.utc)


def _next_added_at(previous: str | None) -> str:
    global _LAST_TS
    now = datetime.now(timezone.utc)
    if previous is not None:
        prev = _parse_iso_utc(previous)
        if now <= prev:
            now = prev + timedelta(microseconds=1)
    with _LAST_TS_GUARD:
        if _LAST_TS is not None and now <= _LAST_TS:
            now = _LAST_TS + timedelta(microseconds=1)
        _LAST_TS = now
    return now.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _serialize_member(member: SpaceMember | None) -> dict[str, str | None] | None:
    if member is None:
        return None
    return {
        "principal": member.principal,
        "mode": member.mode,
        "addedBy": member.added_by,
        "addedAt": member.added_at,
        "removedAt": member.removed_at,
    }


def _deserialize_member(value: object) -> SpaceMember | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != _MEMBER_KEYS:
        raise ValueError("invalid serialized SpaceMember")
    principal, mode = value["principal"], value["mode"]
    added_by, added_at, removed_at = value["addedBy"], value["addedAt"], value["removedAt"]
    if (
        not isinstance(principal, str)
        or not principal
        or mode not in ("ro", "rw")
        or not isinstance(added_by, str)
        or not added_by
        or not isinstance(added_at, str)
        or not added_at
        or (removed_at is not None and (not isinstance(removed_at, str) or not removed_at))
    ):
        raise ValueError("invalid SpaceMember field value")
    return SpaceMember(principal, mode, added_by, added_at, removed_at)


def read_redemption_record(
    path: Path, *, space_id: str, invite_id: str, decision: bool = False
) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error
    keys = _RECORD_KEYS | {"generation", "boundSubject"} if decision else _RECORD_KEYS
    if decision and isinstance(raw, dict) and isinstance(raw.get("confirmedV1"), dict):
        keys = keys | {"confirmedV1"}
    states = ("pending", "completed", "withdrawn") if decision else ("pending", "completed")
    if (
        not isinstance(raw, dict)
        or set(raw) != keys
        or type(raw["version"]) is not int
        or raw["version"] != (_DECISION_VERSION if decision else _RECORD_VERSION)
        or raw["state"] not in states
        or (decision and (
            not isinstance(raw["generation"], str) or not raw["generation"]
            or not isinstance(raw["boundSubject"], str)
        ))
    ):
        raise _AdmitFailure("AUTHORITY_UNREACHABLE")
    for field in ("tailnetId", "spaceId", "aclSpaceId", "inviteId", "peer", "deviceId", "uid"):
        val = raw[field]
        if not isinstance(val, str) or not val or len(val) > _MAX_FIELD_LEN:
            raise _AdmitFailure("AUTHORITY_UNREACHABLE")
    if raw["spaceId"] != space_id or raw["inviteId"] != invite_id:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE")
    try:
        _parse_iso_utc(raw["dirAddedAt"])
        _parse_iso_utc(raw["aclAddedAt"])
        _deserialize_member(raw["dirExpected"])
        _deserialize_member(raw["aclExpected"])
    except ValueError as error:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error
    return dict(raw)


def write_redemption_record(path: Path, record: Mapping[str, Any]) -> None:
    try:
        atomic_json_write(path, dict(record))
        fsync_directory(path.parent)
    except OSError as error:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error


def _read_left_orgs_strict(home: Path) -> set[str]:
    path = home / _LEFT_ORGS_RELPATH
    if not path.exists():
        return set()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error
    if not isinstance(raw, list) or any(not isinstance(item, str) or not item for item in raw):
        raise _AdmitFailure("AUTHORITY_UNREACHABLE")
    return set(raw)


def admission_facade(app: Any) -> Any:
    runtime = getattr(app, "_orgfs_runtime", None)
    if runtime is None:
        require = getattr(app, "_require_orgfs_runtime", None)
        if callable(require):
            try:
                runtime = require()
            except Exception as error:  # noqa: BLE001
                raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error
    facade = getattr(runtime, "facade", None) if runtime is not None else None
    if (
        facade is None
        or not callable(getattr(facade, "read_space_members", None))
        or not callable(getattr(facade, "invite_if_member_row", None))
    ):
        raise _AdmitFailure("AUTHORITY_UNREACHABLE")
    return facade


def _local_authority_uri(app: Any) -> str | None:
    user_id = getattr(app, "user_id", None)
    if not isinstance(user_id, str) or not user_id.strip():
        return None
    uid_ref = f"u.{user_id.strip()}"
    return canonical_user_uri(uid_ref) if is_user_id_segment(uid_ref) else None


def _local_owner_uris(app: Any) -> set[str]:
    uris: set[str] = set()
    raw_owner = getattr(app, "owner", None)
    if isinstance(raw_owner, str) and raw_owner.strip():
        try:
            uris.add(canonical_user_uri(raw_owner.removeprefix("user:").strip()))
        except ValueError:
            pass
    authority = _local_authority_uri(app)
    if authority is not None:
        uris.add(authority)
    return uris


def _local_legacy_bindings_strict(app: Any, home: Path) -> dict[str, str]:
    authority = _local_authority_uri(app)
    issuer = getattr(app, "user_issuer", None)
    if authority is None or not isinstance(issuer, str) or not issuer.strip():
        return {}
    try:
        binding = read_home_binding(home)
    except (IdentityRecordError, OSError, ValueError) as error:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error
    owner_name = str(getattr(app, "owner", "") or "").removeprefix("user:").strip()
    if (
        binding is not None
        and binding.owner == owner_name
        and canonical_user_uri(f"u.{binding.user_id}") == authority
        and binding.issuer == normalize_issuer(issuer)
    ):
        return {binding.owner: authority.removeprefix("user:")}
    return {}


def _space_roles_strict(
    fs: Any, space_id: str, owner: str, *, member_modes: tuple[str, ...]
) -> dict[str, str]:
    try:
        roles = {owner.removeprefix("user:"): "owner"}
        for member in fs.members(space_id):
            if member.space_id == space_id and member.mode in member_modes:
                roles.setdefault(member.user.removeprefix("user:"), "member")
        return roles
    except (OrgFsError, OSError, ValueError) as error:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error


def _resolve_acl_space_strict(
    fs: Any, spaces: Mapping[str, Any], directory_space: Any, *, invalid_code: str
) -> Any:
    try:
        meta = fs.space_meta(directory_space.space_id)
    except (OrgFsError, OSError, ValueError) as error:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error
    acl_space_id = meta.get("aclSpaceId") if isinstance(meta, Mapping) else None
    if not isinstance(acl_space_id, str) or not acl_space_id or acl_space_id == directory_space.space_id:
        raise _AdmitFailure(invalid_code)
    acl_space = spaces.get(acl_space_id)
    if acl_space is None or acl_space.owner != directory_space.owner:
        raise _AdmitFailure(invalid_code)
    return acl_space


def _validated_cell_org_members(cell: Any) -> Mapping[str, Mapping[str, Any]]:
    org_members = cell.param("org.members")
    if not isinstance(org_members, Mapping):
        raise _AdmitFailure("AUTHORITY_UNREACHABLE")
    for uid_key, entry in org_members.items():
        if not isinstance(uid_key, str) or not uid_key or not isinstance(entry, Mapping):
            raise _AdmitFailure("AUTHORITY_UNREACHABLE")
    return org_members


def _require_owner_cell_strict(
    app: Any,
    *,
    space_id: str,
    tailnet_id: str,
    parent_space_id: str | None,
    invalid_code: str,
) -> Any:
    """Require a live, non-retired, topologically valid authority org cell; never treat absent as empty."""
    if getattr(app, "_cell_runtime_closed", False):
        raise _AdmitFailure("AUTHORITY_UNREACHABLE")
    runtime = getattr(app, "_cell_runtime", None)
    authority = _local_authority_uri(app)
    if runtime is None:
        if getattr(app, "state_dir", None) is None or authority is None:
            raise _AdmitFailure("AUTHORITY_UNREACHABLE")
        try:
            from mobe.core.app.composition.cells import cell_runtime

            runtime = cell_runtime(app)
        except Exception as error:  # noqa: BLE001
            raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error
    if runtime is None:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE")
    rt_authority = getattr(getattr(runtime, "identity", None), "authority", None)
    effective_authority = rt_authority if isinstance(rt_authority, str) and rt_authority else authority
    if not effective_authority:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE")
    try:
        cell = runtime.lookup(keyed_cell_id("org", effective_authority, space_id))
    except Exception as error:  # noqa: BLE001
        raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error
    if cell is None or getattr(cell, "retired", False):
        raise _AdmitFailure("AUTHORITY_UNREACHABLE")
    _validated_cell_org_members(cell)
    if cell.param("org.directorySpace") != space_id or cell.param("org.tailnet") != tailnet_id:
        raise _AdmitFailure(invalid_code)
    cell_parent = cell.param("org.parent")
    if parent_space_id is None:
        if cell_parent is not None:
            raise _AdmitFailure(invalid_code)
    elif not isinstance(cell_parent, Mapping) or cell_parent.get("directorySpace") != parent_space_id:
        raise _AdmitFailure(invalid_code)
    return cell


def _uid_in_cell_strict(
    cell: Any,
    bare_uid: str,
    principal: str,
    bindings: Mapping[str, str],
    extra_aliases: tuple[str, ...] = (),
) -> bool:
    org_members = _validated_cell_org_members(cell)
    candidates = {bare_uid, principal, *extra_aliases}
    for alias in extra_aliases:
        candidates.add(canonical_user_uri(alias))
    for legacy_owner, uid_ref in bindings.items():
        if bare_uid in (legacy_owner, uid_ref) or any(a in (legacy_owner, uid_ref) for a in extra_aliases):
            candidates.update({legacy_owner, uid_ref})
    for member in cell.members:
        ref = str(member.ref)
        if ref in candidates or ref.removeprefix("user:") in candidates:
            return True
    for key, entry in org_members.items():
        if key in candidates or key.removeprefix("user:") in candidates:
            return True
        username = entry.get("username")
        if isinstance(username, str) and username.removeprefix("user:").strip() in candidates:
            return True
    return False


def _matches_legacy_owner(
    bare_uid: str, roles: Mapping[str, str], bindings: Mapping[str, str]
) -> bool:
    return any(
        (bare_uid == uid_ref and legacy_owner in roles)
        or (bare_uid == legacy_owner and uid_ref in roles)
        for legacy_owner, uid_ref in bindings.items()
    )


def _verify_scope_and_parent_chain(
    app: Any,
    fs: Any,
    home: Path,
    *,
    tailnet_id: str,
    space_id: str,
    bare_uid: str,
) -> tuple[Any, Any, Any]:
    """Verify target scope, ownership, ACL binding, authority org cells, and sub-org ancestry."""
    left = _read_left_orgs_strict(home)
    try:
        all_spaces = fs.spaces()
    except (OrgFsError, OSError, ValueError) as error:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error
    spaces, directories = _index_org_spaces(all_spaces)
    target = spaces.get(space_id)
    if target is None or org_from_space_name(target.name, space_id=target.space_id) is None:
        raise _AdmitFailure("INVITE_INVALID")

    local_owners = _local_owner_uris(app)
    if not local_owners or target.owner not in local_owners:
        raise _AdmitFailure("AUTHORITY_REQUIRED")
    if hasattr(fs, "author") and fs.author != target.owner:
        raise _AdmitFailure("AUTHORITY_REQUIRED")

    chain, root_tailnet = _walk_active_org_chain(fs, spaces, directories, target, left=left)
    if root_tailnet != tailnet_id:
        raise _AdmitFailure("INVITE_INVALID")

    acl_spaces: list[Any] = []
    cells: list[Any] = []
    for idx, (hop_space, hop_meta) in enumerate(chain):
        invalid_code = "INVITE_INVALID" if idx == 0 else "ORG_ACTION_NOT_AUTHORIZED"
        acl_spaces.append(_resolve_acl_space_strict(fs, spaces, hop_space, invalid_code=invalid_code))
        parent_id = hop_meta.get("parentSpaceId")
        cells.append(
            _require_owner_cell_strict(
                app,
                space_id=hop_space.space_id,
                tailnet_id=tailnet_id,
                parent_space_id=parent_id if isinstance(parent_id, str) else None,
                invalid_code=invalid_code,
            )
        )

    for (anc_space, _anc_meta), anc_acl in zip(chain[1:], acl_spaces[1:], strict=True):
        try:
            anc_dir_snap = fs.read_space_members(anc_space.space_id)
            anc_acl_snap = fs.read_space_members(anc_acl.space_id)
        except (OrgFsError, OSError, ValueError) as error:
            raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error
        anc_roles = _space_roles_strict(
            fs, anc_space.space_id, anc_space.owner, member_modes=("rw",)
        )
        in_dir = anc_dir_snap.owner.removeprefix("user:") == bare_uid or any(
            row.removed_at is None
            and row.mode == "rw"
            and row.principal.removeprefix("user:") == bare_uid
            for row in anc_dir_snap.rows
        )
        in_acl = anc_acl_snap.owner.removeprefix("user:") == bare_uid or any(
            row.removed_at is None
            and row.mode in ("ro", "rw")
            and row.principal.removeprefix("user:") == bare_uid
            for row in anc_acl_snap.rows
        )
        if not (in_dir and in_acl and bare_uid in anc_roles):
            raise _AdmitFailure("ORG_ACTION_NOT_AUTHORIZED")

    return target, acl_spaces[0], cells[0]


def _cas_invite(
    fs: Any,
    space_id: str,
    principal: str,
    mode: str,
    *,
    expected: SpaceMember | None,
    added_at: str,
) -> None:
    try:
        fs.invite_if_member_row(
            space_id, principal, mode, expected=expected, added_at=added_at
        )
    except OrgFsError as error:
        if error.code == "stale-write":
            raise _AdmitFailure("MEMBER_CONFLICT") from error
        if error.code == "not-owner":
            raise _AdmitFailure("AUTHORITY_REQUIRED") from error
        raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error
    except (OSError, ValueError) as error:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error


def _apply_redemption_writes(
    fs: Any,
    record_path: Path,
    record: dict[str, Any],
    *,
    principal: str,
    targets: tuple[tuple[str, str, str, SpaceMember | None, bool, SpaceMember | None, str], ...],
    guard=None,
) -> None:
    pending_writes: list[tuple[str, str, SpaceMember | None, str]] = []
    for space_id, mode, space_owner, current_row, is_active, expected, added_at in targets:
        already_done = (
            current_row is not None
            and current_row.removed_at is None
            and current_row.mode == mode
            and current_row.added_by == space_owner
            and current_row.added_at == added_at
        )
        if already_done:
            continue
        if record["version"] == _DECISION_VERSION and record["state"] == "completed":
            raise _AdmitFailure("MEMBER_CONFLICT")
        if current_row != expected or is_active:
            raise _AdmitFailure("MEMBER_CONFLICT")
        pending_writes.append((space_id, mode, expected, added_at))

    for space_id, mode, expected, added_at in pending_writes:
        if guard is not None and not guard():
            raise _AdmitFailure("INVITE_BINDING_CHANGED")
        _cas_invite(fs, space_id, principal, mode, expected=expected, added_at=added_at)

    if record["state"] != "completed":
        write_redemption_record(record_path, {**record, "state": "completed"})


def _inspect_target_membership(
    app: Any, fs: Any, home: Path, *, space_id: str, acl_space_id: str,
    target: Any, target_cell: Any, bare_uid: str, principal: str,
    extra_aliases: tuple[str, ...] = (),
) -> tuple[SpaceMember | None, SpaceMember | None, bool, bool, bool, bool, bool, bool]:
    try:
        dir_snap = fs.read_space_members(space_id)
        acl_snap = fs.read_space_members(acl_space_id)
    except (OrgFsError, OSError, ValueError) as error:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE") from error
    target_roles = _space_roles_strict(fs, space_id, target.owner, member_modes=("rw", "ro"))
    bindings = _local_legacy_bindings_strict(app, home)
    conflict_ids = {bare_uid, *extra_aliases}
    dir_row = next((row for row in dir_snap.rows if row.principal == principal), None)
    acl_row = next((row for row in acl_snap.rows if row.principal == principal), None)
    dir_owner = dir_snap.owner.removeprefix("user:") in conflict_ids
    acl_owner = acl_snap.owner.removeprefix("user:") in conflict_ids
    dir_active = dir_owner or any(
        row.removed_at is None and row.principal.removeprefix("user:") in conflict_ids
        for row in dir_snap.rows
    )
    acl_active = acl_owner or any(
        row.removed_at is None and row.principal.removeprefix("user:") in conflict_ids
        for row in acl_snap.rows
    )
    roles_active = any(
        cid in target_roles or _matches_legacy_owner(cid, target_roles, bindings)
        for cid in conflict_ids
    )
    cell_active = _uid_in_cell_strict(target_cell, bare_uid, principal, bindings, extra_aliases)
    return (dir_row, acl_row, dir_owner, acl_owner, dir_active, acl_active, roles_active, cell_active)


def _subject_aliases(subject: str) -> tuple[str, ...]:
    sub = _valid_field(subject)
    try:
        canonical_user_uri(sub)
    except ValueError as error:
        raise _AdmitFailure("BAD_REQUEST") from error
    return (sub,) if is_user_id_segment(sub) else (sub, f"u.{sub}")


def precheck_org_member_admission(
    app: Any,
    *,
    tailnet_id: str,
    space_id: str,
    owner: str,
    verified_sub: str | None = None,
) -> str:
    """Read-only admission precheck before BetterAuth mailbox approval."""
    from .reconciliation.seats import verified_seat_version

    try:
        verified_seat_version(
            app, tailnet_id=tailnet_id, space_id=space_id, owner=owner, verified_sub=verified_sub,
        )
        return ""
    except _AdmitFailure as failure:
        return failure.code
    except Exception:  # noqa: BLE001
        return "AUTHORITY_UNREACHABLE"


def _notification_org_name(fs: Any, space_id: str) -> str | None:
    try:
        return read_org_name(fs, space_id)
    except Exception:
        return None


def admit_org_member(
    app: Any, *, tailnet_id: str, space_id: str, invite_id: str, owner: str, device_id: str, peer: str,
    generation: str | None = None, bound_subject: str = "", confirmed=None, guard=None,
) -> str:
    """Admit an authenticated invite redeemer into the target directory and ACL."""
    claim_releasable = False
    try:
        tailnet_id, space_id, invite_id = _valid_field(tailnet_id), _valid_field(space_id), _valid_field(invite_id)
        owner, device_id, peer = _valid_field(owner), _valid_field(device_id), _valid_field(peer)
        try:
            principal = canonical_user_uri(owner)
        except ValueError as error:
            raise _AdmitFailure("BAD_REQUEST") from error
        decision = generation is not None
        if decision:
            generation = _valid_field(generation)
        elif bound_subject:
            raise _AdmitFailure("BAD_REQUEST")
        aliases = _subject_aliases(bound_subject) if bound_subject else ()
        bare_uid = owner
        home_raw = getattr(app, "mobe_home", None)
        if not home_raw:
            raise _AdmitFailure("AUTHORITY_UNREACHABLE")
        home, fs = Path(home_raw), admission_facade(app)

        with serialized_redemption(home, space_id, invite_id, principal) as record_path:
            existing = read_redemption_record(
                record_path, space_id=space_id, invite_id=invite_id, decision=decision,
            )
            if existing is not None and existing.get("confirmedV1") != confirmed:
                raise _AdmitFailure("MEMBER_CONFLICT")
            if confirmed is not None and (guard is None or not decision):
                raise _AdmitFailure("AUTHORITY_UNREACHABLE")
            claim_releasable = existing is None
            target, acl_space, target_cell = _verify_scope_and_parent_chain(
                app, fs, home, tailnet_id=tailnet_id, space_id=space_id, bare_uid=bare_uid,
            )
            acl_space_id = acl_space.space_id
            dir_row, acl_row, dir_owner_match, acl_owner_match, dir_active, acl_active, roles_active, cell_active = (
                _inspect_target_membership(
                    app, fs, home, space_id=space_id, acl_space_id=acl_space_id,
                    target=target, target_cell=target_cell, bare_uid=bare_uid, principal=principal,
                    extra_aliases=aliases,
                )
            )

            if existing is None:
                if dir_active or acl_active or roles_active or cell_active:
                    raise _AdmitFailure("MEMBER_CONFLICT")
                dir_expected, acl_expected = dir_row, acl_row
                dir_added_at = _next_added_at(dir_row.added_at if dir_row is not None else None)
                acl_added_at = _next_added_at(acl_row.added_at if acl_row is not None else None)
                record: dict[str, Any] = {
                    "version": _RECORD_VERSION,
                    "tailnetId": tailnet_id,
                    "spaceId": space_id,
                    "aclSpaceId": acl_space_id,
                    "inviteId": invite_id,
                    "peer": peer,
                    "deviceId": device_id,
                    "uid": principal,
                    "dirExpected": _serialize_member(dir_row),
                    "dirAddedAt": dir_added_at,
                    "aclExpected": _serialize_member(acl_row),
                    "aclAddedAt": acl_added_at,
                    "state": "pending",
                }
                if decision:
                    record.update(version=_DECISION_VERSION, generation=generation, boundSubject=bound_subject)
                if confirmed is not None:
                    record["confirmedV1"] = confirmed
                claim_releasable = False
                write_redemption_record(record_path, record)
            else:
                identity_matches = (
                    existing["state"] != "withdrawn"
                    and existing.get("generation") == generation
                    and existing.get("boundSubject", "") == bound_subject
                    and existing["tailnetId"] == tailnet_id
                    and existing["spaceId"] == space_id
                    and existing["aclSpaceId"] == acl_space_id
                    and existing["inviteId"] == invite_id
                    and existing["peer"] == peer
                    and existing["deviceId"] == device_id
                    and existing["uid"] == principal
                )
                if not identity_matches:
                    if dir_active or acl_active or roles_active or cell_active:
                        raise _AdmitFailure("MEMBER_CONFLICT")
                    if existing["uid"] == principal and existing["deviceId"] == device_id:
                        raise _AdmitFailure("MEMBER_CONFLICT")
                    raise _AdmitFailure("INVITE_CONSUMED")
                if dir_owner_match or acl_owner_match or cell_active:
                    raise _AdmitFailure("MEMBER_CONFLICT")
                record = existing
                dir_expected = _deserialize_member(existing["dirExpected"])
                acl_expected = _deserialize_member(existing["aclExpected"])
                dir_added_at = existing["dirAddedAt"]
                acl_added_at = existing["aclAddedAt"]

            _apply_redemption_writes(
                fs,
                record_path,
                record,
                principal=principal, guard=guard,
                targets=(
                    (space_id, _DIRECTORY_MODE, target.owner, dir_row, dir_active, dir_expected, dir_added_at),
                    (acl_space_id, _ACL_MODE, acl_space.owner, acl_row, acl_active, acl_expected, acl_added_at),
                ),
            )
            if record["state"] != "completed" and principal not in _local_owner_uris(app):
                member_joined(
                    app, org=target.name, org_name=_notification_org_name(fs, space_id),
                    member=principal, added_at=dir_added_at,
                )
            return ""
    except _AdmitFailure as failure:
        if claim_releasable:
            return _RELEASABLE_BUSINESS_CODES.get(failure.code, failure.code)
        return failure.code
    except Exception:  # noqa: BLE001
        return "AUTHORITY_UNREACHABLE"


__all__ = [
    "admission_facade", "admit_org_member", "precheck_org_member_admission",
    "read_redemption_record", "redemption_key", "refresh_org_admission",
    "serialized_redemption", "serve_org_admission", "write_redemption_record",
]
