"""Assemble the authenticated fixed-authority OrgFS description exchange."""

import json
from typing import Any

from mobe.core.edge.adapters.storage.replicated_spaces.interface import OrgFsError
from mobe.core.runtime.ports import SpaceAdmissionSnapshot
from mobe.identity import ORG_META_DOC, org_from_space_name
from mobe.kernel import canonical_user_uri


def _admission_scope(fs: Any, space_id: str) -> tuple[str, str, str]:
    """Resolve the committed directory, root Tailnet ID and owner for the target."""
    spaces = {space.space_id: space for space in fs.spaces()}
    target = spaces.get(space_id)
    if target is None:
        raise OrgFsError("unknown-space", {"spaceId": space_id})
    directories = {}
    matches = []
    for space in spaces.values():
        if org := org_from_space_name(space.name):
            directories.setdefault(org, []).append(space.space_id)
            if space.owner == target.owner and (
                space.space_id == space_id or fs.space_meta(space.space_id).get("aclSpaceId") == space_id
            ):
                matches.append(space.space_id)
    if len(matches) != 1:
        raise OrgFsError("unknown-space", {"spaceId": space_id})
    directory_id = matches[0]
    directory = spaces[directory_id]
    seen = set()
    declared_tailnet = None
    while directory.space_id not in seen:
        seen.add(directory.space_id)
        if directories.get(directory.name) != [directory.space_id] or directory.owner != target.owner:
            break
        try:
            text, _ = fs.read_text(directory.space_id, ORG_META_DOC)
            meta = json.loads(text)
        except ValueError:
            break
        if not isinstance(meta, dict) or meta.get("state") != "active":
            break
        parent, parent_id, tailnet = meta.get("parent"), meta.get("parentSpaceId"), meta.get("tailnetId")
        if parent is None and parent_id is None and tailnet is None:
            if declared_tailnet in (None, directory.space_id):
                return directory_id, directory.space_id, target.owner
            break
        if (
            not all(isinstance(value, str) and value for value in (parent, parent_id, tailnet))
            or directories.get(parent) != [parent_id]
            or declared_tailnet not in (None, tailnet)
        ):
            break
        declared_tailnet = tailnet
        directory = spaces[parent_id]
    raise OrgFsError("invalid-argument", {"reason": "invalid-org-admission-binding"})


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
    runtime = app._require_orgfs_runtime()
    fs = runtime.facade
    bound_directory, tailnet_id, owner = scope = _admission_scope(fs, space_id)
    if directory_id != bound_directory:
        raise OrgFsError("unknown-space", {"spaceId": space_id})
    current = fs.read_admission_snapshot(space_id)
    app._start_forwarding_supervisor()
    supervisor = app._forwarding_supervisor
    if supervisor is None:
        raise OrgFsError("unavailable", {"reason": "admission-authority-unavailable"})
    reply = supervisor.membership_request("org-admission-fetch", {"tailnetId": tailnet_id, "spaceId": space_id})
    status = supervisor.membership_request("membership-status", {"tailnetId": tailnet_id})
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
