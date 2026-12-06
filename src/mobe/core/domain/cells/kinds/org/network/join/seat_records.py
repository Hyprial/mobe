"""Persist a seat redemption on its existing owner-protected invite document."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from mobe.core.runtime.ports import SpaceMember
from mobe.kernel import canonical_user_uri, is_user_id_segment

from .seats import InviteSeatRedemption, OrgInviteSeatBinding, OrgInviteSeats


def invite_seat_fields(invite: OrgInviteSeats) -> dict[str, object]:
    """Fields added to the existing invite record before distributing its link."""
    binding = invite.binding
    return {
        "seatBinding": {
            "spaceId": binding.directory_space,
            "aclSpaceId": binding.acl_space,
            "parentOrg": binding.parent_org,
            "authority": binding.authority,
            "owner": binding.owner,
            "issuer": binding.issuer,
        },
        "targetUid": invite.target_uid,
    }


def _string(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError
    return value


def _instant(value: object) -> datetime:
    stamp = datetime.fromisoformat(_string(value))
    if stamp.tzinfo is None:
        raise ValueError
    return stamp


def _prior_row(value: object, uid: str) -> SpaceMember | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError
    row = SpaceMember(**value)
    if (
        row.principal != canonical_user_uri(uid) or row.mode not in ("ro", "rw")
        or not row.added_by or not row.added_at or not row.removed_at
    ):
        raise ValueError
    return row


def _redemption(value: object) -> InviteSeatRedemption | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError
    uid = _string(value["uid"])
    added_at = _string(value["addedAt"])
    if not is_user_id_segment(uid):
        raise ValueError
    _instant(added_at)
    return InviteSeatRedemption(
        uid, added_at, _prior_row(value["previousAcl"], uid), _prior_row(value["previousDirectory"], uid),
    )


def read_invite_seats(invite_id: str, record: dict, directory_space: str) -> OrgInviteSeats | None:
    if "seatBinding" not in record:
        return None
    binding = record["seatBinding"]
    if record["tokenDigest"] != invite_id or binding["spaceId"] != directory_space:
        raise ValueError
    parent_org = binding["parentOrg"]
    target_uid = record["targetUid"]
    if parent_org is not None:
        _string(parent_org)
    if target_uid is not None and not is_user_id_segment(_string(target_uid)):
        raise ValueError
    identity = OrgInviteSeatBinding(
        _string(record["org"]), directory_space, _string(binding["aclSpaceId"]), parent_org,
        _string(binding["authority"]), _string(binding["owner"]), _string(binding["issuer"]),
    )
    return OrgInviteSeats(
        invite_id, identity, _instant(record["expiresAt"]).timestamp(), target_uid, _redemption(record.get("redemption")),
    )


def invite_redemption_fields(redemption: InviteSeatRedemption) -> dict[str, object]:
    return {
        "uid": redemption.uid,
        "addedAt": redemption.added_at,
        "previousAcl": asdict(redemption.previous_acl) if redemption.previous_acl is not None else None,
        "previousDirectory": asdict(redemption.previous_directory) if redemption.previous_directory is not None else None,
    }
