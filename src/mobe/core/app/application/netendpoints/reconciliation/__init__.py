"""Reconcile one committed invitation page per authority, outside peer exchanges."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from mobe.core.domain.cells.kinds.org.interface import (
    AdmissionSeats,
    matches_invitation_issuance,
)
from mobe.core.runtime.ports import AllLocal, Op, RootSpace, TailnetPort
from mobe.kernel import canonical_user_uri

from ..org_admission import (
    admission_facade,
    admit_org_member,
    read_redemption_record,
    redemption_key,
    serialized_redemption,
    write_redemption_record,
)


def _authority(table):
    if table.role != "authority" or table.closed or not table.member_ready:
        return None
    if table.revision is None or not 0 < table.revision < 2**64:
        return None
    rows = [m for m in table.members if m.device_id == table.authority_device_id]
    if len(rows) != 1 or rows[0].state != "active":
        return None
    member = rows[0]
    if not all(
        (member.device_id, member.owner, member.master_public, member.server_public)
    ):
        return None
    return member.device_id, member.owner, member.master_public, member.server_public


def _current_member(table, row):
    if (
        table.tailnet_id != row["tailnetId"]
        or row["deviceId"] == table.authority_device_id
    ):
        return None
    members = [m for m in table.members if m.device_id == row["deviceId"]]
    if len(members) != 1:
        return None
    member = members[0]
    if (
        member.owner != row["owner"]
        or member.master_public != row["masterPublic"]
        or member.server_public != row["serverPublic"]
        or member.state not in ("active", "tombstone")
    ):
        return None
    if member.state == "active":
        authority = next(
            m for m in table.members if m.device_id == table.authority_device_id
        )
        if member.client_public_by_server.get(authority.server_public) != row["peer"]:
            return None
    return member


def _matches_consumer(record, row, principal):
    return (
        all(
            row[k] == record[k] for k in ("generation", "tailnetId", "peer", "deviceId")
        )
        and record["uid"] == principal
        and record["boundSubject"] == row.get("boundSubject", "")
    )


def _seats(record) -> AdmissionSeats:
    return AdmissionSeats(
        principal=record["uid"],
        directory_id=record["spaceId"],
        directory_added_at=record["dirAddedAt"],
        acl_id=record["aclSpaceId"],
        acl_added_at=record["aclAddedAt"],
    )


def _withdraw_seats(app, row) -> bool:
    principal = canonical_user_uri(row["owner"])
    space, invite = row["spaceId"], row["inviteId"]
    with serialized_redemption(Path(app.mobe_home), space, invite, principal) as path:
        record = read_redemption_record(
            path, space_id=space, invite_id=invite, decision=True
        )
        if record is None:
            return True
        if not _matches_consumer(record, row, principal):
            return False
        if record["state"] == "withdrawn":
            return True
        _seats(record).withdraw(admission_facade(app))
        write_redemption_record(path, {**record, "state": "withdrawn"})
        return True


def _removed_seat(app, row) -> bool:
    principal = canonical_user_uri(row["owner"])
    space, invite = row["spaceId"], row["inviteId"]
    with serialized_redemption(Path(app.mobe_home), space, invite, principal) as path:
        record = read_redemption_record(
            path, space_id=space, invite_id=invite, decision=True
        )
        if not record or not _matches_consumer(record, row, principal):
            return False
        return _seats(record).was_removed(
            admission_facade(app), completed=record["state"] == "completed"
        )


def _apply(app, service: TailnetPort, table, row) -> bool:
    """Return whether the scan can pass this decision, including ineligible rows."""
    member = _current_member(table, row)
    if member is None or not matches_invitation_issuance(Path(app.mobe_home), row):
        return True
    root = row["spaceId"] == table.tailnet_id
    if row["state"] == "withdrawn" or (member.state == "tombstone" and root):
        if not _withdraw_seats(app, row):
            return False
        if root and member.state == "active" and table.revision is not None:
            operation = redemption_key(row["generation"], row["inviteId"])
            service.revoke_withdrawn_device(
                table.tailnet_id,
                member.device_id,
                table.revision,
                Op(f"withdraw-{operation}-{table.revision}", deadline=1.0),
            )
        return True
    if member.state != "active":
        return True
    result = admit_org_member(
        app,
        tailnet_id=table.tailnet_id,
        space_id=row["spaceId"],
        invite_id=row["inviteId"],
        generation=row["generation"],
        owner=member.owner,
        bound_subject=row.get("boundSubject", ""),
        device_id=member.device_id,
        peer=row["peer"],
    )
    if result in {
        "NO_WRITE_MEMBER_CONFLICT",
        "NO_WRITE_INVITE_INVALID",
        "NO_WRITE_ORG_ACTION_NOT_AUTHORIZED",
    } or (result == "MEMBER_CONFLICT" and _removed_seat(app, row)):
        service.withdraw_invitation(
            table.tailnet_id, row["inviteId"], row["generation"]
        )
    elif result:
        app._log("warn", "org", "org.invite_reconciliation_deferred", code=result)
        return False
    return True


def _scan_page(app, service: TailnetPort, initial, authority, after: str) -> str:
    network = initial.tailnet_id
    rows, cursor = service.invitation_decisions(network, after)
    table = None
    blocked = False
    for row in rows:
        if row["state"] == "issued":
            blocked = True
        elif row["deviceId"]:
            if table is None:
                target = service.bind(RootSpace(space_id=network))
                current = service.status(target, deadline=1.0).tailnets
                if len(current) != 1 or current[0].tailnet_id != network:
                    return ""
                table = current[0]
                if _authority(table) != authority or table.revision < initial.revision:
                    return ""
            try:
                if not _apply(app, service, table, row):
                    blocked = True
            except Exception:
                app._log("warn", "org", "org.invite_reconciliation_failed")
                blocked = True
        if not blocked:
            after = row["inviteId"]
    return after if blocked else cursor


def reconcile_invitations(app: Any) -> None:
    """Pull a bounded page per authority. A restart or invalid page resets its cursor."""
    service = getattr(app, "_tailnet_service", None)
    if service is None:
        return
    try:
        tables = service.status(AllLocal(), deadline=1.0).tailnets
    except Exception:
        app._log("warn", "org", "org.invite_roster_unavailable")
        return
    cursors = getattr(app, "_invitation_cursors", {})
    app._invitation_cursors = {}
    counts = Counter(table.tailnet_id for table in tables)
    for initial in tables:
        network = initial.tailnet_id
        authority = _authority(initial)
        if authority is None or counts[network] != 1:
            continue
        try:
            cursor = _scan_page(
                app, service, initial, authority, cursors.get(network, "")
            )
            if cursor:
                app._invitation_cursors[network] = cursor
        except Exception:
            app._log("warn", "org", "org.invite_decisions_unavailable")
