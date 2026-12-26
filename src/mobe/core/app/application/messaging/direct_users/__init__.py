"""Project stable user identifiers only from current, authenticated organization seats."""

from __future__ import annotations

from collections import Counter
import re
import threading
from typing import Any

from mobe.core.app.application.netendpoints.org_admission import _admission_scope
from mobe.core.edge.adapters.storage.replicated_spaces.interface import OrgFsError
from mobe.core.runtime.ports import TailnetError
from mobe.identity import org_from_space_name
from mobe.kernel import DaemonRequestError, ipc_errors, is_user_id_segment


_ROSTER_OUTAGES = frozenset({
    "AUTHORITY_UNREACHABLE", ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT, "FORWARD_PROTOCOL", "MEMBERSHIP_LEASE_EXPIRED",
})
_ROSTER_DENIALS = frozenset({"MEMBER_REVOKED", "MEMBER_CONFLICT", "AUTHORITY_PIN_MISMATCH", "MEMBER_UNKNOWN"})

_TRACE_LOCK = threading.Lock()


def _trace_route(
    app: Any, reason: str, *, key: tuple[str, ...] = ("default",), peer_device: str | None = None,
    deduplicate: bool = False, count: int | None = None,
) -> None:
    """Only closed categories may enter the local log, never wire values or exception text.

    ``key`` is ``(kind,)`` or ``(kind, space_id, ...)``.
    """
    trace = getattr(app, "_log_trace", None)
    if trace is None:
        return
    if deduplicate:
        with _TRACE_LOCK:
            states = getattr(app, "_direct_route_trace", None)
            if states is None:
                states = app._direct_route_trace = {}
            cleared = reason == "clear"
            if states.get(key) == (None if cleared else reason):
                return
            if cleared:
                states.pop(key, None)
            else:
                states[key] = reason
    fields: dict[str, Any] = {"reason": reason}
    if peer_device is not None:
        fields["peerDevice"] = peer_device
    if count is not None:
        fields["count"] = count
    trace("info" if reason == "clear" else "warn", "group.application.route", **fields)


def _prune_owner_route_state(app: Any, spaces: set[str]) -> None:
    with _TRACE_LOCK:
        states = getattr(app, "_direct_route_trace", None) or {}
        for key in [key for key in states if len(key) > 1 and key[1] not in spaces]:
            states.pop(key)


_IDENTITY_ERRORS = _ROSTER_OUTAGES | _ROSTER_DENIALS | {
    "ROSTER_ROLLBACK", "MEMBERSHIP_NOT_INITIALIZED", "PEER_UPGRADE_REQUIRED",
}


def _read_roster(
    app: Any, fs: Any, space: str, *, report_outage: bool = False, raise_outage: bool = True,
    trace_key: tuple[str, ...] = ("default",), deduplicate: bool = False,
) -> tuple[dict[str, Any] | None, str | None]:
    read = getattr(app, "_dm_roster", None)
    if not callable(read):
        return None, None
    try:
        directory, network, _ = _admission_scope(fs, space)
        if directory != space:
            return None, None
        view = read(network, space)
    except TailnetError as error:
        if report_outage:
            reason = error.code if error.code in _ROSTER_OUTAGES or error.code in _ROSTER_DENIALS else "roster_error"
            _trace_route(app, reason, key=trace_key, deduplicate=deduplicate)
            if error.code in _ROSTER_OUTAGES and raise_outage:
                raise ipc_errors.DaemonUnavailableError("group application roster unavailable") from None
        return None, error.code if error.code in _IDENTITY_ERRORS else "ROSTER_UNAVAILABLE"
    except (OrgFsError, DaemonRequestError, RuntimeError, OSError, ValueError):
        if report_outage:
            _trace_route(
                app, "roster_read_failed", key=trace_key, deduplicate=deduplicate,
            )
        return None, None
    verified = _validate_roster(view, space, network)
    if verified is None and report_outage and deduplicate:
        _trace_route(
            app, "ROSTER_INVALID", key=trace_key, deduplicate=True,
        )
    return verified, "ROSTER_INVALID" if verified is None else None


def verified_roster(
    app: Any, fs: Any, space: str, *, report_outage: bool = False, raise_outage: bool = False,
    trace_key: tuple[str, ...] = ("default",), deduplicate: bool = False, errors: set[str] | None = None,
) -> dict[str, Any] | None:
    """Discovery omits unavailable rosters. An explicit application needs the transport failure instead."""
    view, error = _read_roster(
        app,
        fs,
        space,
        report_outage=report_outage,
        raise_outage=raise_outage,
        trace_key=trace_key,
        deduplicate=deduplicate,
    )
    if error is not None and errors is not None:
        errors.add(error)
    return view


def listed_roster(app: Any, fs: Any, space: str, *, receiving: bool = False) -> dict[str, Any] | None:
    """The seats that this device proves alone, from the signed device list and its own directory.

    ``complete`` in the answer means that no other device has a seat there.
    """
    read = getattr(app, "_listed_dm_roster", None)
    if not callable(read):
        return None
    try:
        directory, network, _ = _admission_scope(fs, space)
        view = read(network, space, receiving=receiving) if directory == space else None
    except (OrgFsError, DaemonRequestError, RuntimeError, OSError, ValueError):
        return None
    return view if isinstance(view, dict) else None


def _validate_roster(view: Any, space: str, network: str) -> dict[str, Any] | None:
    if not isinstance(view, dict) or view.get("spaceId") != space or view.get("tailnetId") != network:
        return None
    revision = view.get("revision")
    version = view.get("tailnetRevision")
    if (
        not isinstance(revision, str) or re.fullmatch("[0-9a-f]{64}", revision) is None
        or type(version) is not int or version <= 0 or not isinstance(view.get("members"), list)
    ):
        return None
    seen: set[str] = set()
    seats: dict[str, str] = {}
    for row in view["members"]:
        if not isinstance(row, dict) or row.get("state") != "active" or row.get("revision") != revision:
            return None
        uid, device, seat = row.get("uid"), row.get("deviceId"), row.get("addedAt")
        if (
            not isinstance(uid, str) or not is_user_id_segment(uid)
            or not isinstance(device, str) or not device or device in seen
            or not isinstance(seat, str) or not seat or seats.setdefault(seat, uid) != uid
        ):
            return None
        seen.add(device)
    return view


def member_listing(app: Any, fs: Any, space: str) -> dict[str, Any]:
    """Keep directory rows readable even when the authority cannot verify their identities."""
    rows = app._orgfs_json(fs.members(space))
    listed = listed_roster(app, fs, space)
    view, error = (listed, None) if listed and listed["complete"] else _read_roster(app, fs, space)
    found = [known for known in (listed, view) if known is not None]
    if not found:
        return {"members": rows, **({"identityError": error} if error else {})}
    current = app._orgfs_json(fs.members(space))
    if rows != current:
        return {"members": current, "identityError": "ROSTER_CHANGED"}
    seats = {item["addedAt"]: item["uid"] for known in found for item in known["members"]}
    counts = Counter(row.get("added_at") for row in rows)
    for row in rows:
        seat = row.get("added_at")
        if row.get("space_id") == space and counts[seat] == 1 and seat in seats:
            row["uidRef"] = seats[seat]
    return {"members": rows, **({"identityError": error} if error else {})}


def owner_device_status(app: Any, owner: str) -> bool | None:
    """Return whether this daemon can prove it is the sole UID owner device."""
    uid = app._bound_inbox_uid()
    if not uid or owner != uid or not callable(getattr(app, "_dm_roster", None)):
        return False if owner != uid else None
    try:
        fs = app._require_orgfs_runtime().facade
        spaces = sorted(fs.spaces(), key=lambda item: item.space_id)
    except (DaemonRequestError, OrgFsError, OSError, RuntimeError, ValueError):
        return None
    found_local = False
    for space in spaces:
        org = org_from_space_name(space.name, space_id=space.space_id)
        if org is None:
            continue
        listed = listed_roster(app, fs, space.space_id)
        if listed and any(row["uid"] == uid and row["deviceId"] != app.node_id for row in listed["members"]):
            return False
        view = listed if listed and listed["complete"] else verified_roster(app, fs, space.space_id)
        if view is None:
            return None
        members = view["members"]
        if any(row["uid"] == uid and row["deviceId"] != app.node_id for row in members):
            return False
        local = next(
            (row for row in members if row["deviceId"] == app.node_id and row["uid"] == uid),
            None,
        )
        if local is None:
            continue
        found_local = True
    return True if found_local else None
