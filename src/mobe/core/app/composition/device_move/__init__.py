# Nothing calls compose_device_moves() yet; the new Agent move does when it replaces the old one.
"""Give the Agent move the rosters confirmed by the authority devices."""

from __future__ import annotations

from typing import Any

from mobe.core.app.application.messaging.direct_users import verified_roster
from mobe.core.edge.adapters.storage.replicated_spaces.interface import OrgFsError
from mobe.core.edge.adapters.teleport import DeviceMoves
from mobe.core.runtime.ports import AllLocal, read_left_orgs
from mobe.core.runtime.ports.interface import DeviceMovePort, DeviceRosters
from mobe.identity import org_from_space_name
from mobe.kernel import DaemonRequestError


def confirmed_rosters(app: Any, space_id: str | None = None) -> DeviceRosters:
    """Ask every organisation of this device, or only ``space_id``, for its current devices."""
    uid, device_id = app._bound_inbox_uid(), app.node_id
    if not uid:
        return DeviceRosters(None, device_id)
    try:
        fs = app._require_orgfs_runtime().facade
        left = read_left_orgs(app.mobe_home)
        spaces = sorted(
            space.space_id for space in fs.spaces()
            if (org := org_from_space_name(space.name, space_id=space.space_id)) is not None and org not in left
        )
    except (DaemonRequestError, OrgFsError, OSError, RuntimeError, ValueError):
        return DeviceRosters(uid, device_id)
    views, complete, member = [], True, False
    for space in spaces:
        if space_id is not None and space != space_id:
            member = True
            continue
        errors: set[str] = set()
        view = verified_roster(app, fs, space, errors=errors)
        if view is None and errors == {"MEMBER_REVOKED"}:
            continue
        member = True
        if view is None or not any(row["deviceId"] == device_id and row["uid"] == uid for row in view["members"]):
            complete = False
            continue
        views.append(view)
    return DeviceRosters(uid, device_id, member, complete, tuple(views), _removed(app, views))


def _removed(app: Any, views: list[dict[str, Any]]) -> frozenset[str]:
    if not views:
        return frozenset()
    networks = {view["tailnetId"] for view in views}
    try:
        tables = app._tailnet_service.status(AllLocal()).tailnets
    except (OSError, RuntimeError, ValueError):
        return frozenset()
    return frozenset(
        row.device_id for table in tables if table.tailnet_id in networks
        for row in table.members if row.state == "tombstone"
    )


def compose_device_moves(app: Any) -> DeviceMovePort:
    return DeviceMoves(lambda space_id=None: confirmed_rosters(app, space_id), app._device_keys)


__all__ = ["compose_device_moves", "confirmed_rosters"]
