"""Reconcile one committed invitation page per authority, outside peer exchanges."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import time
from typing import Any

from mobe.core.domain.cells.kinds.org.interface import (
    AdmissionSeats,
    existing_seat_issuances,
    mailbox_space_lock,
    matches_invitation_issuance,
    matches_projection,
    read_issuance_state,
    withdraw_seat_grants,
)
from mobe.core.runtime.ports import AllLocal, Op, Scope, TailnetPort
from mobe.kernel import canonical_user_uri

from ..org_admission import (
    _AdmitFailure,
    _admission_scope,
    _local_owner_uris,
    admission_facade,
    admit_org_member,
    read_redemption_record,
    redemption_key,
    serialized_redemption,
    write_redemption_record,
)

from .seats import seat_account, verified_seat_version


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


def _latest_table(service, table):
    """Read the device table again, or None once its authority is no longer the same."""
    target = service.bind(Scope(local_scope_id=table.tailnet_id))
    latest = service.status(target, deadline=1.0).tailnets
    if len(latest) != 1:
        return None
    authority = _authority(latest[0])
    if authority is None or authority != _authority(table):
        return None
    return latest[0]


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


def _withdraw_seats(app, service, row) -> bool:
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
        network = row["tailnetId"]
        home = Path(app.mobe_home)
        fs = admission_facade(app)
        seats = _seats(record)
        if (
            row["state"] == "redeemed"
            and record["state"] == "completed"
            and not seats.was_removed(fs, completed=True)
            and seat_account(home, record, row["owner"])
        ):
            return False
        same_seat = [
            grant for grant in existing_seat_issuances(home, space, network, row["owner"])
            if grant.get("seatWithdrawal") != "complete"
            and all(grant["seatVersion"][key] == record[key] for key in ("aclSpaceId", "dirAddedAt", "aclAddedAt"))
        ]
        if same_seat:
            directory, root, owner = _admission_scope(fs, space)
            if (
                (directory, root) != (space, network)
                or owner not in _local_owner_uris(app)
                or getattr(fs, "author", owner) != owner
            ):
                return False
            scope = Scope(local_scope_id=directory, tailnet_id=root, owns_network=directory == root)
            withdraw_seat_grants(home, service, service.bind(scope), same_seat, now_ms=int(time.time() * 1000))
        seats.withdraw(fs)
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


def _apply(app, service: TailnetPort, table, row) -> None:
    """Apply one authority decision after checking its roster and issuance binding.

    The caller holds the space lock. A removal may have finished while it waited for
    that lock, so the page's table is read again before a seat is written.
    """
    member = _current_member(table, row)
    if member is None or not matches_invitation_issuance(Path(app.mobe_home), row):
        return
    saved = read_issuance_state(Path(app.mobe_home), row["spaceId"], row["generation"])
    seat = saved.get("seatVersion") if saved else None
    if seat is not None and saved.get("seatWithdrawal"):
        return
    root = row["spaceId"] == table.tailnet_id
    if row["state"] == "withdrawn" or (member.state == "tombstone" and root):
        if seat is None and not _withdraw_seats(app, service, row):
            return
        if root and member.state == "active" and table.revision is not None:
            operation = redemption_key(row["generation"], row["inviteId"])
            service.revoke_withdrawn_device(
                table.tailnet_id,
                member.device_id,
                table.revision,
                Op(f"withdraw-{operation}-{table.revision}", deadline=1.0),
            )
        return
    if member.state != "active":
        return
    if seat is not None:
        try:
            current = verified_seat_version(
                app, space_id=row["spaceId"], tailnet_id=table.tailnet_id,
                owner=member.owner, verified_sub=row["boundSubject"],
            )
        except _AdmitFailure as error:
            if error.code not in ("MEMBER_CONFLICT", "INVITE_INVALID", "ORG_ACTION_NOT_AUTHORIZED"):
                raise
            current = None
        if current != seat:
            service.withdraw_invitation(table.tailnet_id, row["inviteId"], row["generation"])
        return
    latest = _latest_table(service, table)
    fresh = _current_member(latest, row) if latest is not None else None
    if fresh is None or fresh.state != "active":
        return

    def guard():
        current = _latest_table(service, table)
        return (
            current is not None
            and _current_member(current, row) == member
            and matches_projection(
                Path(app.mobe_home), admission_facade(app), service, row, _authority(current)
            )
        )

    result = admit_org_member(
        app,
        **({"confirmed": row["confirmedV1"], "guard": guard} if "confirmedV1" in row else {}),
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
        "INVITE_BINDING_CHANGED",
        "NO_WRITE_INVITE_INVALID",
        "NO_WRITE_ORG_ACTION_NOT_AUTHORIZED",
    } or (result == "MEMBER_CONFLICT" and _removed_seat(app, row)):
        service.withdraw_invitation(
            table.tailnet_id, row["inviteId"], row["generation"]
        )
    elif result:
        app._log("warn", "org", "org.invite_reconciliation_deferred", code=result)


def _scan_page(app, service: TailnetPort, initial, authority, after: str) -> str:
    network = initial.tailnet_id
    rows, cursor = service.invitation_decisions(network, after)
    table = None
    for row in rows:
        if row["state"] != "issued" and row["deviceId"]:
            if table is None:
                target = service.bind(Scope(local_scope_id=network))
                current = service.status(target, deadline=1.0).tailnets
                if len(current) != 1 or current[0].tailnet_id != network:
                    return ""
                table = current[0]
                if _authority(table) != authority or table.revision < initial.revision:
                    return ""
            try:
                with mailbox_space_lock(Path(app.mobe_home), row["spaceId"]):
                    _apply(app, service, table, row)
            except Exception:
                app._log("warn", "org", "org.invite_reconciliation_failed")
    return cursor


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
