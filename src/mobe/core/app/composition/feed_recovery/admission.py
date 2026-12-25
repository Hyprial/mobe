"""Require both device registrations on the current organization seat."""

from mobe.core.app.application.messaging.direct_users import listed_roster, verified_roster
from mobe.core.domain.cells.kinds.org.interface import OrgFsDirectoryStore
from mobe.core.runtime.ports.interface import HandoffError
from mobe.identity import read_device_record


def matches(devices, view, peer, uid):
    peers = [d for d in devices if d.device_uid and "d." + d.device_uid == peer]
    if len(peers) > 1:
        raise HandoffError("ambiguous organization device")
    if not peers:
        return False
    device = peers[0]
    return any(
        member["uid"] == uid and member["deviceId"] == device.device_id
        and member["owner"] == device.owner and member["masterPublic"] == device.client_public
        and member["serverPublic"] == device.server_public
        for member in view["members"]
    )


def admitted(app, org, peer):
    placement = app._conversation_placement
    space = placement.org_spaces().get(org)
    if space is None:
        return False
    fs = placement.read_fs()
    view = listed_roster(app, fs, space.space_id) or verified_roster(app, fs, space.space_id)
    local = read_device_record(app.mobe_home)
    uid = app._bound_inbox_uid()
    if not view or not uid or not local or not local.device_uid:
        raise HandoffError("organization permissions unavailable")
    devices, status = OrgFsDirectoryStore(fs, invalid_devices=app._org_directory_quarantine).scan_devices(org)
    if status.get("contentPending") or status.get("dataProblems"):
        raise HandoffError("organization directory incomplete")
    while True:
        if matches(devices, view, "d." + local.device_uid, uid) and matches(devices, view, peer, uid):
            return True
        if view.get("complete", True):
            return False
        view = verified_roster(app, fs, space.space_id)
        if not view:
            raise HandoffError("organization permissions unavailable")
