"""Validate protected Org invitations at the fixed Tailnet authority."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from mobe.identity import org_from_space_name
from mobe.kernel import is_user_id_segment

from ..create import serialized_create
from ..create.sub_org import read_org_meta_fields, walk_parent_chain
from ..directory import OrgFsInviteSeatRecords
from ..state import read_left_orgs
from .seats import OrgInviteSeatBinding, OrgInviteSeatRejected, OrgInviteSeats, commit_invited_seats

if TYPE_CHECKING:
    from ..service import OrgNetworkService


_NODE_KEY = re.compile(r"nodekey:[0-9a-f]{64}")
_SENDER_FIELDS = {"owner", "deviceId", "address", "masterPublic", "serverPublic"}


def _authority_scope(
    service: OrgNetworkService, data: dict[str, Any], org: str, issuer: str,
) -> OrgInviteSeatBinding:
    authority = data["authority"]
    tailnet_id = data["tailnetId"]
    record = service._require_device_record()
    if (
        service._network_isolated
        or authority != service._pinned_tailnet_authority(tailnet_id)
        or authority.get("deviceId") != service._node_id
        or record.device_id != service._node_id
        or record.owner.removeprefix("user:") != service._owner
        or authority.get("owner") != service._owner
        or authority.get("masterPublic") != record.client_public
        or authority.get("serverPublic") != record.server_public
    ):
        raise OrgInviteSeatRejected()
    space = service._require_space(org)
    acl = service._require_acl_space(org)
    cell = service._owner_cell_binding(org) if service._owner_cell_binding is not None else None
    meta = read_org_meta_fields(service._fs, space.space_id)
    if (
        space.name != org or org in read_left_orgs(service._home) or meta.get("state") != "active"
        or space.space_id == acl.space_id or space.owner != acl.owner
        or cell is None or cell.get("directorySpace") != space.space_id or cell.get("tailnet") != tailnet_id
    ):
        raise OrgInviteSeatRejected()
    parent = meta.get("parent")
    if parent is None:
        if (cell.get("parent") is not None or tailnet_id != space.space_id
                or meta.get("parentSpaceId") is not None or meta.get("tailnetId") not in (None, tailnet_id)):
            raise OrgInviteSeatRejected()
    else:
        if not isinstance(parent, str) or org_from_space_name(parent) is None or meta.get("tailnetId") != tailnet_id:
            raise OrgInviteSeatRejected()
        parent_space = service._require_space(parent)
        cell_parent = cell.get("parent")
        if (meta.get("parentSpaceId") != parent_space.space_id
                or not isinstance(cell_parent, Mapping) or cell_parent.get("directorySpace") != parent_space.space_id):
            raise OrgInviteSeatRejected()
    return OrgInviteSeatBinding(org, space.space_id, acl.space_id, parent, service._node_id, space.owner, issuer)


def _read_issued_invite(
    service: OrgNetworkService, data: dict[str, Any], issuer: str, now: float,
) -> tuple[OrgFsInviteSeatRecords, OrgInviteSeats]:
    phase = data["phase"]
    binding = data["orgBinding"]
    sender, peer = data["sender"], data["peer"]
    org, invite_id = binding.get("org"), binding.get("inviteId")
    if (
        phase not in ("authorize", "commit") or not issuer
        or binding.keys() != {"org", "inviteId"} or not isinstance(org, str) or org_from_space_name(org) is None
        or not isinstance(invite_id, str) or not re.fullmatch(r"[0-9a-f]{64}", invite_id)
        or sender.keys() != _SENDER_FIELDS or any(not isinstance(value, str) or not value for value in sender.values())
        or not _NODE_KEY.fullmatch(peer) or not _NODE_KEY.fullmatch(sender["masterPublic"])
        or not _NODE_KEY.fullmatch(sender["serverPublic"]) or sender["deviceId"] == service._node_id
    ):
        raise OrgInviteSeatRejected()
    scope = _authority_scope(service, data, org, issuer)
    records = OrgFsInviteSeatRecords(service._fs, scope)
    invite = records.read_tailnet_invitation(invite_id, {
        "tailnetId": data["tailnetId"], "inviteId": data["tailnetInviteId"], "authority": data["authority"],
    })
    if not now < invite.expires_at:
        raise OrgInviteSeatRejected()
    return records, invite


@serialized_create
def authorize_or_commit_org_invite(
    service: OrgNetworkService, data: dict[str, Any], *, issuer: str, uid: str, now: float,
) -> dict[str, object]:
    """Apply a verified subject from the private sidecar exchange to its issued Org invitation."""
    records, invite = _read_issued_invite(service, data, issuer, now)
    scope = invite.binding
    if (not is_user_id_segment(uid) or invite.target_uid not in (None, uid)
            or (invite.redemption is not None and invite.redemption.uid != uid)):
        raise OrgInviteSeatRejected()
    if scope.parent_org is not None:
        inherited = walk_parent_chain(
            service, child_org=scope.org, parent_org=scope.parent_org, member_uri=uid, committed_member=True,
        )
        if inherited.tailnet_id != data["tailnetId"]:
            raise OrgInviteSeatRejected()
    if data["phase"] == "authorize":
        return {"issuer": issuer, "uid": uid}
    commit_invited_seats(records, service._fs, invite_id=invite.invite_id, binding=scope, issuer=issuer, uid=uid, now=now)
    return {"committed": True}


def serve_org_invite_redemption(
    app: Any, data: dict[str, Any], *, issuer: str, verify: Callable[[str], str | None], clock: Callable[[], float],
) -> dict[str, object] | None:
    from ..ipc import _build_service

    service = _build_service(app)
    if data["phase"] == "authorize":
        _read_issued_invite(service, data, issuer, clock())
        uid = verify(data["idToken"])
    elif data["phase"] == "commit" and data["issuer"] == issuer:
        uid = data["uid"]
    else:
        return None
    if uid is None:
        return None
    return authorize_or_commit_org_invite(service, data, issuer=issuer, uid=uid, now=clock())
