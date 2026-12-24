# Decision record (tailnet-module-unification slice 3, 2026-12-13):
# - Replaces forwarding/membership/removal.py's callback-driven RemovalJournal
#   with explicit typed prepare_revoke, commit_revoke, mark_revoke_projected,
#   pending_self_leaves, and forget_removals operations inside
#   core/edge/services/tailnet/lifecycle/departure/journal.py.
# - Preserves the exact on-disk path (<home>/tailnet/removals/<sha256>.json
#   and .lock), JSON schema, phases, identity/key digests, partial-OrgFS-write
#   subset checks, projection recovery checks, REVISION_CONFLICT proof and
#   non-expanding reconfirmation, MEMBER_CONFLICT replacement-incarnation
#   detection, and document_confirmed=True self-leave sweep semantics (KP-373
#   and KP-374) with zero upward callbacks into OrgFS or owner cells.
# - commit_revoke and mark_revoke_projected acquire only the operation's own
#   keyed lock (never locking unrelated journals) and revalidate operationId,
#   bound scope, phase, confirmed inputs, and applicable seat/identity
#   snapshots under that lock.
"""Callback-free durable removal journal for authority-side tailnet revokes."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import time
from typing import Any, Literal, Never, Protocol
import uuid

from ...maintenance import (
    durable_json_write as atomic_json_write,
)
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.runtime.ports import (
    Binding,
    ConfirmedDevices,
    MembershipSnapshot,
    Op,
    RevokePlan,
    RevokeReceipt,
    RevokeRequest,
    TailnetError,
    TailnetRevokePort,
)
from mobe.kernel import ipc_errors, lock_exclusive, unlock

from ...sidecar import SidecarUnavailableError


class _RemovalNetwork(TailnetRevokePort, Protocol):
    def status(
        self, selection: Binding, deadline: float | None = None, *, refresh: bool = False
    ) -> MembershipSnapshot: ...


_RESUMABLE_SELF_LEAVE_PHASES = frozenset(
    {"orgfs-pending", "tailnet-pending", "revision-conflict", "revision-confirmation"}
)


def identity_digest(row: Mapping[str, Any]) -> str | None:
    """Compute the SHA-256 identity digest for one roster member row."""
    values = [row.get(key) for key in ("owner", "masterPublic", "serverPublic")]
    if not all(isinstance(value, str) and value for value in values):
        return None
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def key_digests(row: Mapping[str, Any]) -> set[str]:
    """Compute the SHA-256 key digest set for one roster member row."""
    return {
        hashlib.sha256(value.encode()).hexdigest()
        for key in ("masterPublic", "serverPublic")
        if isinstance(value := row.get(key), str) and value
    }


def _removals_root(home: Path) -> Path:
    return Path(home) / "tailnet" / "removals"


@contextmanager
def _locked_file(lock_path: Path) -> Iterator[None]:
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        lock_exclusive(descriptor)
        yield
    finally:
        unlock(descriptor)
        os.close(descriptor)


def _iter_locked_journals(home: Path) -> Iterator[tuple[Path, dict[str, Any]]]:
    root = _removals_root(home)
    if not root.exists():
        return
    for path in sorted(root.glob("*.json")):
        with _locked_file(path.with_suffix(".lock")):
            try:
                operation = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(operation, dict):
                yield path, operation


def _stale_confirmation() -> Never:
    raise ForwardingSidecarError(
        "Removal confirmation is stale or incomplete; re-run preview and confirm its exact targets.",
        code="REMOVAL_CONFIRMATION_STALE",
    )


def _table(
    network: _RemovalNetwork, tailnet_id: str, *, deadline: float | None = None, refresh: bool = False
) -> dict[str, Any]:
    root = Binding(tailnet_id, tailnet_id, tailnet_id, True)
    snapshot = network.status(root, deadline=deadline, refresh=refresh)
    if snapshot.source == "unavailable":
        raise SidecarUnavailableError("Tailnet sidecar unavailable.", code="MEMBERSHIP_NOT_INITIALIZED")
    table = snapshot.tailnet(tailnet_id)
    if table is None:
        raise ForwardingSidecarError("Tailnet not initialized.", code="MEMBERSHIP_NOT_INITIALIZED")
    if (
        table.revision is None or not 0 <= table.revision < 2**64
        or table.role not in ("authority", "member")
        or not table.authority_device_id
        or not table.members_available
        or any(
            not member.owner or not member.device_id or member.state not in ("active", "tombstone")
            for member in table.members
        )
    ):
        raise ForwardingSidecarError("Incomplete membership roster.", code="INVALID_STATUS")
    return {**table.to_dict(), "authorityDeviceIds": table.authority_device_ids}


def _targets(
    table: Mapping[str, Any], owner: str, only_device: str | None, selected: Sequence[str] | None = None
) -> list[str]:
    return sorted(
        row["deviceId"]
        for row in table["members"]
        if row["owner"] == owner
        and row["state"] == "active"
        and (only_device is None or row["deviceId"] == only_device)
        and (selected is None or row["deviceId"] in selected)
    )


def _normalize_selection(device_ids: Any) -> list[str]:
    if (
        isinstance(device_ids, (str, bytes))
        or not isinstance(device_ids, Sequence)
        or not device_ids
        or any(not isinstance(device, str) or not device.strip() for device in device_ids)
    ):
        raise ForwardingSidecarError(
            "deviceIds must be a non-empty list of device IDs.",
            code=ipc_errors.INVALID_ARGUMENT,
        )
    return sorted(set(device_ids))


def _selection(table: Mapping[str, Any], owner: str, device_ids: Any) -> list[str]:
    selected = _normalize_selection(device_ids)
    missing = sorted(set(selected) - set(_targets(table, owner, None)))
    if missing:
        raise ForwardingSidecarError(
            f"Device IDs are not active devices of {owner}: {missing}", code="DEVICE_NOT_FOUND"
        )
    return selected


def _remaining(table: Mapping[str, Any], owner: str, selected: Sequence[str]) -> list[str]:
    return sorted(set(_targets(table, owner, None)) - set(selected))


def _same_targets(operation: Mapping[str, Any], table: Mapping[str, Any], only_device: str | None) -> bool:
    return (
        operation["authorityDeviceId"] == table["authorityDeviceId"]
        and (only_device is None or only_device != table["authorityDeviceId"])
        and operation["deviceIds"]
        == _targets(table, operation["owner"], only_device, operation.get("selectedDeviceIds"))
        and operation["targetIdentityDigests"]
        == {
            row["deviceId"]: identity_digest(row)
            for row in table["members"]
            if row["deviceId"] in operation["deviceIds"]
        }
    )


def _plain_seat(seat_snapshot: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    return {space_id: dict(rows) for space_id, rows in seat_snapshot.items()}


def _same_seat(operation: Mapping[str, Any], seat_snapshot: Mapping[str, Mapping[str, Any]]) -> bool:
    current = _plain_seat(seat_snapshot)
    original = operation.get("_memberSeat")
    if original is None or original.keys() != current.keys():
        return False
    if operation["phase"] in ("orgfs-pending", "tailnet-pending") and not operation.get("selectedDeviceIds"):
        return all(rows.items() <= original[space_id].items() for space_id, rows in current.items())
    return current == original


def _can_project(
    network: _RemovalNetwork,
    operation: Mapping[str, Any],
    seat_snapshot: Mapping[str, Mapping[str, Any]] | None,
    *,
    deadline: float | None = None,
) -> bool:
    if seat_snapshot is None or not _same_seat(operation, seat_snapshot):
        return False
    table = _table(network, operation["tailnetId"], deadline=deadline)
    if table["authorityDeviceId"] != operation["authorityDeviceId"] or table["role"] != "authority":
        return False
    identities = operation["targetIdentityDigests"]
    target_keys = set(operation["targetKeyDigests"])
    for row in table["members"]:
        device = row["deviceId"]
        if device in identities and (row["state"] == "active" or identity_digest(row) != identities[device]):
            return False
        if row["state"] == "active" and key_digests(row) & target_keys:
            return False
    return True


def _refresh_revision(
    network: _RemovalNetwork, operation: Mapping[str, Any], *, deadline: float | None = None
) -> dict[str, Any]:
    if operation.get("revisionConflictProof") != "authority-rejected-before-commit":
        raise ForwardingSidecarError("No proof of an uncommitted revoke.", code="OPERATION_CONFLICT")
    table = _table(network, operation["tailnetId"], deadline=deadline, refresh=operation["role"] != "authority")
    if table["authorityDeviceId"] != operation["authorityDeviceId"]:
        raise ForwardingSidecarError(
            "Authority changed; resume on the pinned authority.", code="AUTHORITY_REQUIRED"
        )
    targets = set(operation["deviceIds"])
    identities = operation.get("targetIdentityDigests", {})
    if any(not identities.get(device) for device in targets):
        raise ForwardingSidecarError("Original target identities cannot be proved.", code="OPERATION_CONFLICT")
    rows = {row["deviceId"]: row for row in table["members"]}
    previous_keys = set(operation.get("targetKeyDigests", []))
    if targets and not previous_keys:
        raise ForwardingSidecarError("Original target keys cannot be proved.", code="OPERATION_CONFLICT")
    for device, row in rows.items():
        digest = identity_digest(row)
        if (device in targets and digest != identities[device]) or (
            device not in targets
            and row["state"] == "active"
            and (digest in identities.values() or bool(key_digests(row) & previous_keys))
        ):
            raise ForwardingSidecarError(
                "A replacement incarnation requires a separate operation.", code="MEMBER_CONFLICT"
            )
    remaining = sorted(device for device in targets if device in rows and rows[device]["state"] == "active")
    return {
        "oldRevision": operation["expectedRevision"],
        "newRevision": table["revision"],
        "remainingDeviceIds": remaining,
        "alreadyRemovedDeviceIds": sorted(targets - set(remaining)),
        "unselectedDeviceIds": sorted(
            device
            for device, row in rows.items()
            if device not in targets and row["state"] == "active" and row["owner"] == operation["owner"]
        ),
    }


def _common_fields(target: Binding, operation: Mapping[str, Any], *, journal_key: str = "") -> dict[str, Any]:
    selected = operation.get("selectedDeviceIds")
    remaining = operation.get("remainingDeviceIds")
    pending_ids = operation.get("pendingDeviceIds")
    return {
        "target": target,
        "operation_id": operation["operationId"],
        "owner": operation["owner"],
        "phase": operation["phase"],
        "confirmed": bool(operation["confirmed"]),
        "device_ids": tuple(operation.get("deviceIds", ())),
        "expected_revision": operation.get("expectedRevision"),
        "authority_device_id": operation.get("authorityDeviceId"),
        "role": operation.get("role"),
        "reason": operation.get("reason", "operator-removal"),
        "tailnet_unchanged": bool(operation.get("tailnetUnchanged", False)),
        "target_identity_digests": dict(operation.get("targetIdentityDigests", {})),
        "target_key_digests": tuple(operation.get("targetKeyDigests", ())),
        "selected_device_ids": tuple(selected) if selected is not None else None,
        "remaining_device_ids": tuple(remaining) if remaining is not None else None,
        "membership_action": operation.get("membershipAction"),
        "revision_refresh": operation.get("revisionRefresh"),
        "revision_audit": tuple(operation.get("revisionAudit", ())),
        "result": operation.get("result"),
        "upper_layer_receipt": operation.get("upperLayerReceipt"),
        "zenoh_deny": operation.get("zenohDeny"),
        "pending_device_ids": tuple(pending_ids) if pending_ids is not None else None,
        "revision_conflict_proof": operation.get("revisionConflictProof"),
        "journal_key": journal_key,
    }


def _plan(
    target: Binding,
    operation: Mapping[str, Any],
    *,
    journal_key: str,
    needs_upper_write: bool = False,
    pending_projection: bool = False,
) -> RevokePlan:
    return RevokePlan(
        **_common_fields(target, operation, journal_key=journal_key),
        needs_upper_write=needs_upper_write,
        pending_projection=pending_projection,
    )


def _receipt(
    target: Binding, operation: Mapping[str, Any], *, journal_key: str, pending_projection: bool
) -> RevokeReceipt:
    return RevokeReceipt(
        **_common_fields(target, operation, journal_key=journal_key),
        needs_upper_write=False,
        pending_projection=pending_projection,
    )


_HEX_DIGITS = frozenset("0123456789abcdef")


def _require_journal_key(journal_key: str) -> str:
    if (
        not isinstance(journal_key, str)
        or len(journal_key) != 64
        or any(ch not in _HEX_DIGITS for ch in journal_key)
    ):
        _stale_confirmation()
    return journal_key


def _validate_bound_state(
    operation: Mapping[str, Any],
    bound: RevokePlan | RevokeReceipt,
) -> None:
    if tuple(operation.get("deviceIds", ())) != bound.device_ids:
        _stale_confirmation()
    if operation.get("expectedRevision") != bound.expected_revision:
        _stale_confirmation()
    if operation.get("authorityDeviceId") != bound.authority_device_id:
        _stale_confirmation()
    if operation.get("reason") != bound.reason:
        _stale_confirmation()
    if operation.get("targetIdentityDigests") != dict(bound.target_identity_digests):
        _stale_confirmation()
    if tuple(operation.get("targetKeyDigests", ())) != bound.target_key_digests:
        _stale_confirmation()
    raw_selected = operation.get("selectedDeviceIds")
    actual_selected = tuple(raw_selected) if raw_selected is not None else None
    if actual_selected != bound.selected_device_ids:
        _stale_confirmation()
    raw_pending = operation.get("pendingDeviceIds")
    actual_pending = tuple(raw_pending) if raw_pending is not None else None
    if actual_pending != bound.pending_device_ids:
        _stale_confirmation()


def _mutable_copy(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _mutable_copy(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_mutable_copy(item) for item in value]
    return value


def _prepare_locked(
    *,
    path: Path,
    journal_key: str,
    network: _RemovalNetwork,
    target: Binding,
    request: RevokeRequest,
    owner: str,
    confirmed: bool,
    operation_id: str | None,
    device_ids: list[str] | None,
    seat_snapshot: Mapping[str, Mapping[str, Any]] | None,
    local_device: str,
    operator: str,
    track_projection: bool,
    require_seat: bool,
    deadline: float | None,
) -> RevokePlan:
    tailnet_id = target.tailnet_id
    only_device = request.only_device
    document_confirmed = request.document_confirmed
    try:
        operation: dict[str, Any] | None = json.loads(path.read_text())
    except FileNotFoundError:
        operation = None

    selected = operation.get("selectedDeviceIds") if operation and confirmed and not document_confirmed else None
    if not confirmed and only_device is None and request.selected_device_ids is not None:
        selected = _normalize_selection(request.selected_device_ids)

    effective_track_projection = selected is not None and track_projection and seat_snapshot is not None
    if confirmed and not document_confirmed and (
        operation is None or operation["operationId"] != operation_id or operation["deviceIds"] != device_ids
    ):
        _stale_confirmation()

    if operation and operation["phase"] == "complete":
        projection = operation.get("_cellProjection")
        if (
            not document_confirmed
            and projection == "pending"
            and "_memberSeat" in operation
            and seat_snapshot is None
        ):
            _stale_confirmation()
        if (
            not document_confirmed
            and (projection == "pending" or (projection == "complete" and confirmed))
            and _can_project(network, operation, seat_snapshot, deadline=deadline)
        ):
            if not track_projection or selected != operation["selectedDeviceIds"]:
                _stale_confirmation()
            return _plan(
                target, operation, journal_key=journal_key, pending_projection=(projection == "pending")
            )
        if confirmed and not document_confirmed:
            _stale_confirmation()

    if document_confirmed and operation is not None:
        if operation["phase"] in ("pending-confirmation", "pending-authority"):
            operation = None
        elif operation["phase"] != "complete" and operation.get("selectedDeviceIds") is not None:
            _stale_confirmation()

    if (
        not confirmed
        and operation
        and operation["phase"] != "complete"
        and selected != operation.get("selectedDeviceIds")
    ):
        if operation["phase"] not in ("pending-confirmation", "pending-authority"):
            _stale_confirmation()
        operation = None

    if operation and operation["phase"] in ("pending-confirmation", "pending-authority", "orgfs-pending"):
        if "_memberSeat" in operation and seat_snapshot is None:
            _stale_confirmation()
        seat_required = (
            "_memberSeat" in operation
            or (seat_snapshot is not None and (not operation["deviceIds"] or effective_track_projection))
        )
        table = _table(network, tailnet_id, deadline=deadline)
        resolving = (
            request.seat_fence_pending and operation["phase"] == "orgfs-pending"
            and operation["confirmed"] and selected is None and only_device is None
        )
        if (not resolving and not _same_targets(operation, table, only_device)) or (
            seat_required and seat_snapshot is not None and not _same_seat(operation, seat_snapshot)
        ):
            if confirmed or (operation["phase"] == "orgfs-pending" and operation["deviceIds"]):
                _stale_confirmation()
            operation = None
        elif request.seat_fence_revision is not None:
            if (
                operation["phase"] != "orgfs-pending" or selected is not None or only_device is not None
                or table["role"] != "authority" or table["revision"] != request.seat_fence_revision
            ):
                _stale_confirmation()
            operation["expectedRevision"] = table["revision"]
            atomic_json_write(path, operation)

    if (
        operation is not None
        and operation["phase"] in ("tailnet-pending", "revision-conflict", "revision-confirmation")
        and "_memberSeat" in operation
        and seat_snapshot is None
    ):
        _stale_confirmation()

    if operation is None or operation["phase"] == "complete":
        tailnet = _table(network, tailnet_id, deadline=deadline)
        if selected is not None:
            selected = _selection(tailnet, owner, selected)
        targets = _targets(tailnet, owner, only_device, selected)
        authority = tailnet["authorityDeviceId"]
        authorities = set(tailnet.get("authorityDeviceIds") or [authority])
        if authorities.intersection(targets) or only_device in authorities:
            raise ForwardingSidecarError(
                "Authority cannot be removed; use a transfer maintenance procedure.",
                code="LAST_AUTHORITY_REFUSED",
            )
        if (
            operation is not None
            and not targets
            and selected == operation.get("selectedDeviceIds")
        ):
            if selected is not None:
                return _plan(target, operation, journal_key=journal_key)
            if seat_snapshot is not None:
                if not any(seat_snapshot.values()):
                    return _plan(target, operation, journal_key=journal_key)
            elif not require_seat and "_memberSeat" not in operation:
                return _plan(target, operation, journal_key=journal_key)
            else:
                _stale_confirmation()
        if require_seat and seat_snapshot is None and (
            not targets or (selected is not None and track_projection)
        ):
            _stale_confirmation()
        if local_device in targets and only_device != local_device:
            raise ForwardingSidecarError(
                "Local device requires an explicit self-leave.", code="SELF_REVOKE_REFUSED"
            )
        initial_phase = "pending-confirmation"
        initial_confirmed = False
        if document_confirmed:
            initial_phase = "orgfs-pending" if tailnet["role"] == "authority" else "pending-authority"
            initial_confirmed = tailnet["role"] == "authority"
        operation = {
            "operationId": uuid.uuid4().hex,
            "tailnetId": tailnet_id,
            "owner": owner,
            "deviceIds": targets,
            "expectedRevision": tailnet["revision"],
            "authorityDeviceId": tailnet["authorityDeviceId"],
            "role": tailnet["role"],
            "phase": initial_phase,
            "reason": request.reason,
            "confirmed": initial_confirmed,
            "targetIdentityDigests": {
                row["deviceId"]: identity_digest(row)
                for row in tailnet["members"]
                if row["deviceId"] in targets
            },
            "targetKeyDigests": sorted(
                {
                    digest
                    for row in tailnet["members"]
                    if row["deviceId"] in targets
                    for digest in key_digests(row)
                }
            ),
        }
        if selected is not None:
            operation.update(
                selectedDeviceIds=selected,
                membershipAction="preserved",
                remainingDeviceIds=_remaining(tailnet, owner, selected),
            )
        if seat_snapshot is not None and (not targets or effective_track_projection or (request.seat_fence_pending and selected is None)):
            operation["_memberSeat"] = _plain_seat(seat_snapshot)
        atomic_json_write(path, operation)

    if selected is not None:
        if ("_memberSeat" in operation or (require_seat and track_projection)) and (
            not track_projection or seat_snapshot is None or not _same_seat(operation, seat_snapshot)
        ):
            _stale_confirmation()
        operation["remainingDeviceIds"] = _remaining(
            _table(network, tailnet_id, deadline=deadline), owner, operation["deviceIds"]
        )

    if operation["phase"] == "revision-conflict":
        operation["revisionRefresh"] = _refresh_revision(network, operation, deadline=deadline)
        operation["phase"] = "revision-confirmation"
        atomic_json_write(path, operation)
        if not document_confirmed:
            return _plan(target, operation, journal_key=journal_key)

    if operation["phase"] == "revision-confirmation":
        if not confirmed:
            return _plan(target, operation, journal_key=journal_key)
        refresh = operation["revisionRefresh"]
        operation.setdefault("revisionAudit", []).append(
            refresh
            | {
                "confirmedAtMs": int(time.time() * 1000),
                "operator": operator,
                "operatorDeviceId": local_device,
            }
        )
        operation["expectedRevision"] = refresh["newRevision"]
        operation["pendingDeviceIds"] = refresh["remainingDeviceIds"]
        operation["phase"] = "tailnet-pending"
        operation["confirmed"] = True
        operation.pop("revisionConflictProof", None)
        atomic_json_write(path, operation)

    local_zero_target_leave = (
        not operation["deviceIds"]
        and only_device == local_device
        and owner == operator.removeprefix("user:")
    )
    requires_authority = (
        operation["role"] != "authority"
        and operation["deviceIds"] != [local_device]
        and not local_zero_target_leave
    )
    if not confirmed and not operation["confirmed"]:
        if requires_authority:
            operation["phase"] = "pending-authority"
            atomic_json_write(path, operation)
        return _plan(target, operation, journal_key=journal_key)

    operation["confirmed"] = True
    if requires_authority:
        operation["phase"] = "pending-authority"
        atomic_json_write(path, operation)
        return _plan(target, operation, journal_key=journal_key)

    if operation["phase"] in ("pending-confirmation", "pending-authority"):
        if request.seat_fence_pending and selected is None:
            if seat_snapshot is None:
                _stale_confirmation()
            operation["_memberSeat"] = _plain_seat(seat_snapshot)
        operation["phase"] = "orgfs-pending"
        atomic_json_write(path, operation)

    if operation["phase"] == "orgfs-pending":
        return _plan(target, operation, journal_key=journal_key, needs_upper_write=(selected is None))

    return _plan(target, operation, journal_key=journal_key)


def _commit_locked(
    *,
    path: Path,
    journal_key: str,
    operation: dict[str, Any],
    network: _RemovalNetwork,
    target: Binding,
    upper_receipt: Literal["committed", "preserved"],
    seat_snapshot: Mapping[str, Mapping[str, Any]] | None,
    deadline: float | None,
) -> RevokeReceipt:
    if operation["phase"] == "orgfs-pending":
        operation["upperLayerReceipt"] = upper_receipt
        operation["zenohDeny"] = "not-implemented-0.5.5.1"
        operation["phase"] = "tailnet-pending"
        atomic_json_write(path, operation)
    pending_targets = tuple(operation.get("pendingDeviceIds", operation["deviceIds"]))
    selection = ConfirmedDevices(
        device_ids=pending_targets,
        expected_revision=operation["expectedRevision"],
        authority_device_id=operation["authorityDeviceId"],
        target_identity_digests=operation.get("targetIdentityDigests", {}),
        target_key_digests=tuple(operation.get("targetKeyDigests", ())),
        reason=operation["reason"],
        confirmed=True,
    )
    try:
        receipt = network.revoke_devices(
            target=target,
            selection=selection,
            op=Op(operation_id=operation["operationId"], deadline=deadline),
        )
    except TailnetError as error:
        if error.code == "REVISION_CONFLICT":
            operation.update(
                phase="revision-conflict",
                confirmed=False,
                revisionConflictProof="authority-rejected-before-commit",
            )
            atomic_json_write(path, operation)
        raise

    if receipt.tailnet_unchanged:
        operation["tailnetUnchanged"] = True
    else:
        operation["result"] = _mutable_copy(receipt.result)
    operation["phase"] = "complete"
    if operation.get("selectedDeviceIds") is not None and "_memberSeat" in operation:
        operation["_cellProjection"] = "pending"
    atomic_json_write(path, operation)
    pending_projection = operation.get("_cellProjection") == "pending"
    if pending_projection:
        if not _can_project(network, operation, seat_snapshot, deadline=deadline):
            _stale_confirmation()
    return _receipt(target, operation, journal_key=journal_key, pending_projection=pending_projection)


@dataclass(frozen=True, slots=True)
class RemovalJournal:
    """The single durable removal log bound to a home and its device network."""

    home: Path
    network: _RemovalNetwork

    def prepare_revoke(
        self,
        target: Binding,
        request: RevokeRequest,
        *,
        confirmed: bool,
        operation_id: str | None,
        device_ids: Sequence[str] | None,
        seat_snapshot: Mapping[str, Mapping[str, Any]] | None,
        local_device: str,
        operator: str,
        track_projection: bool = True,
        require_seat: bool = False,
        deadline: float | None = None,
    ) -> RevokePlan:
        """Prepare or advance a journaled revocation up to upper-layer commit."""
        if not isinstance(target, Binding):
            raise TypeError(f"target must be a Binding, got {type(target).__name__}")
        if not isinstance(request, RevokeRequest):
            raise TypeError(f"request must be a RevokeRequest, got {type(request).__name__}")

        owner = request.owner.removeprefix("user:")
        operator_name = operator or local_device
        if not target.owns_network or not target.tailnet_id:
            return RevokePlan(
                target=target,
                operation_id=operation_id or uuid.uuid4().hex,
                owner=owner,
                phase="complete",
                confirmed=confirmed,
                device_ids=(),
                reason=request.reason,
                tailnet_unchanged=True,
            )

        if confirmed and not request.document_confirmed and (
            not isinstance(operation_id, str)
            or not operation_id
            or isinstance(device_ids, (str, bytes))
            or not isinstance(device_ids, Sequence)
            or any(not isinstance(device, str) for device in device_ids)
        ):
            _stale_confirmation()

        root = _removals_root(self.home)
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        key = hashlib.sha256(json.dumps([target.tailnet_id, owner, request.only_device]).encode()).hexdigest()
        path = root / f"{key}.json"
        with _locked_file(root / f"{key}.lock"):
            return _prepare_locked(
                path=path,
                journal_key=key,
                network=self.network,
                target=target,
                request=request,
                owner=owner,
                confirmed=confirmed,
                operation_id=operation_id,
                device_ids=list(device_ids) if device_ids is not None else None,
                seat_snapshot=seat_snapshot,
                local_device=local_device,
                operator=operator_name,
                track_projection=track_projection,
                require_seat=require_seat,
                deadline=deadline,
            )

    def commit_revoke(
        self,
        target: Binding,
        plan: RevokePlan,
        *,
        upper_receipt: Literal["committed", "preserved"],
        local_device: str,
        operator: str,
        seat_snapshot: Mapping[str, Mapping[str, Any]] | None = None,
        deadline: float | None = None,
    ) -> RevokeReceipt:
        """Record upper-layer completion and execute member-revoke under keyed lock."""
        del local_device, operator
        if not isinstance(target, Binding):
            raise TypeError(f"target must be a Binding, got {type(target).__name__}")
        if not isinstance(plan, RevokePlan):
            raise TypeError(f"plan must be a RevokePlan, got {type(plan).__name__}")
        if upper_receipt not in ("committed", "preserved"):
            raise ValueError(f"unsupported upper_receipt: {upper_receipt!r}")
        if plan.target != target:
            _stale_confirmation()
        if not target.owns_network or not target.tailnet_id:
            return RevokeReceipt(
                target=target,
                operation_id=plan.operation_id,
                owner=plan.owner,
                phase="complete",
                confirmed=True,
                device_ids=(),
                tailnet_unchanged=True,
            )

        key = _require_journal_key(plan.journal_key)
        root = _removals_root(self.home)
        path = root / f"{key}.json"
        with _locked_file(root / f"{key}.lock"):
            try:
                operation = json.loads(path.read_text())
            except (OSError, ValueError):
                _stale_confirmation()
            if (
                not isinstance(operation, dict)
                or operation.get("tailnetId") != target.tailnet_id
                or operation.get("operationId") != plan.operation_id
                or operation.get("owner") != plan.owner
                or operation.get("confirmed") is not True
                or operation.get("phase") not in ("orgfs-pending", "tailnet-pending")
                or operation.get("phase") != plan.phase
            ):
                _stale_confirmation()
            if (upper_receipt == "preserved") != (operation.get("selectedDeviceIds") is not None):
                _stale_confirmation()
            _validate_bound_state(operation, plan)
            if "_memberSeat" in operation and (
                seat_snapshot is None or not _same_seat(operation, seat_snapshot)
            ):
                _stale_confirmation()
            return _commit_locked(
                path=path,
                journal_key=key,
                operation=operation,
                network=self.network,
                target=target,
                upper_receipt=upper_receipt,
                seat_snapshot=seat_snapshot,
                deadline=deadline,
            )

    def mark_revoke_projected(
        self,
        target: Binding,
        receipt: RevokePlan | RevokeReceipt,
        *,
        seat_snapshot: Mapping[str, Mapping[str, Any]],
        local_device: str,
        operator: str,
        deadline: float | None = None,
    ) -> RevokeReceipt:
        """Acknowledge owner-cell device projection under the keyed journal lock."""
        del local_device, operator
        if not isinstance(target, Binding):
            raise TypeError(f"target must be a Binding, got {type(target).__name__}")
        if not isinstance(receipt, (RevokePlan, RevokeReceipt)):
            raise TypeError(
                f"receipt must be a RevokePlan or RevokeReceipt, got {type(receipt).__name__}"
            )
        if receipt.target != target or receipt.phase != "complete" or receipt.confirmed is not True:
            _stale_confirmation()
        key = _require_journal_key(receipt.journal_key)
        root = _removals_root(self.home)
        path = root / f"{key}.json"
        with _locked_file(root / f"{key}.lock"):
            try:
                operation = json.loads(path.read_text())
            except (OSError, ValueError):
                _stale_confirmation()
            if (
                not isinstance(operation, dict)
                or operation.get("tailnetId") != target.tailnet_id
                or operation.get("operationId") != receipt.operation_id
                or operation.get("owner") != receipt.owner
                or operation.get("confirmed") is not True
                or operation.get("phase") != "complete"
                or operation.get("_cellProjection") not in ("pending", "complete")
            ):
                _stale_confirmation()
            _validate_bound_state(operation, receipt)
            if not _can_project(self.network, operation, seat_snapshot, deadline=deadline):
                _stale_confirmation()
            if operation["_cellProjection"] == "pending":
                operation["_cellProjection"] = "complete"
                atomic_json_write(path, operation)
            return _receipt(target, operation, journal_key=key, pending_projection=False)

    def pending_self_leaves(self, target: Binding) -> tuple[str, ...]:
        """Return owners with unfinished self-leave journals for ``target``."""
        if not isinstance(target, Binding):
            raise TypeError(f"target must be a Binding, got {type(target).__name__}")
        if not target.owns_network or not target.tailnet_id:
            return ()
        owners: list[str] = []
        for _path, operation in _iter_locked_journals(self.home):
            if (
                operation.get("tailnetId") != target.tailnet_id
                or operation.get("reason") != "self-leave"
                or operation.get("phase") not in _RESUMABLE_SELF_LEAVE_PHASES
            ):
                continue
            owner = operation.get("owner")
            if isinstance(owner, str) and owner:
                owners.append(owner)
        return tuple(sorted(set(owners)))

    def forget_removals(self, target: Binding) -> int:
        """Drop every pending/completed journal entry for ``target`` under lock."""
        if not isinstance(target, Binding):
            raise TypeError(f"target must be a Binding, got {type(target).__name__}")
        if not target.owns_network or not target.tailnet_id:
            return 0
        removed = 0
        for path, operation in _iter_locked_journals(self.home):
            if operation.get("tailnetId") != target.tailnet_id:
                continue
            path.unlink(missing_ok=True)
            removed += 1
        return removed


__all__ = ["RemovalJournal", "identity_digest", "key_digests"]
