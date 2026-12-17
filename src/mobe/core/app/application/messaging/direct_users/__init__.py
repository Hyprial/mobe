"""Project stable user identifiers only from current, authenticated organization seats."""

from __future__ import annotations

from collections import Counter
import re
from typing import Any

from mobe.core.app.application.netendpoints.org_admission import _admission_scope
from mobe.core.edge.adapters.storage.replicated_spaces.interface import OrgFsError
from mobe.core.runtime.ports import TailnetError
from mobe.kernel import DaemonRequestError, ipc_errors, is_user_id_segment


def verified_roster(app: Any, fs: Any, space: str, *, report_outage: bool = False) -> dict[str, Any] | None:
    """Discovery omits unavailable rosters. An explicit application needs the transport failure instead."""
    read = getattr(app, "_dm_roster", None)
    if not callable(read):
        return None
    try:
        directory, network, _ = _admission_scope(fs, space)
        if directory != space:
            return None
        view = read(network, space)
    except TailnetError as error:
        if report_outage and error.code in {"AUTHORITY_UNREACHABLE", "MEMBERSHIP_SIDECAR_TIMEOUT", "FORWARD_PROTOCOL"}:
            raise ipc_errors.DaemonUnavailableError("group application roster unavailable") from None
        return None
    except (OrgFsError, DaemonRequestError, RuntimeError, OSError, ValueError):
        return None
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


def member_rows(app: Any, fs: Any, space: str) -> list[dict[str, Any]]:
    """Use the local seat's immutable admission stamp, never its display name."""
    rows = app._orgfs_json(fs.members(space))
    view = verified_roster(app, fs, space)
    if view is None or rows != app._orgfs_json(fs.members(space)):
        return rows
    seats = {item["addedAt"]: item["uid"] for item in view["members"]}
    counts = Counter(row.get("added_at") for row in rows)
    for row in rows:
        seat = row.get("added_at")
        if row.get("space_id") == space and counts[seat] == 1 and seat in seats:
            row["uidRef"] = seats[seat]
    return rows
