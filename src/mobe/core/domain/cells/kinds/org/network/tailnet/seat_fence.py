"""Order authority-local seat removal against existing-member invite consumption."""

from mobe.core.runtime.ports import Binding, Op, Scope, TailnetError
from mobe.kernel import ipc_errors

from ..request.issuer import replay_bound_invite
from ..request.store import write_issuance_state


def _recover_invite_id(port, target, row, now_ms):
    from ..service import OrgNetworkError

    try:
        return replay_bound_invite(port, target, row, deadline=1.0)["inviteId"]
    except OrgNetworkError as error:
        expired = row["expiresAtMs"] <= now_ms
        if error.code != "INVITE_WITHDRAWN" and not (error.code == "BAD_REQUEST" and expired):
            raise
        after = ""
        while True:
            decisions, after = port.invitation_decisions(row["tailnetId"], after)
            for decision in decisions:
                if decision["generation"] == row["operationId"] and decision["spaceId"] == row["spaceId"]:
                    return decision["inviteId"]
            if not after:
                if error.code == "INVITE_WITHDRAWN":
                    raise error
                return None


def _settle_root_device(port, root, receipt, operation, planned):
    def table():
        tables = port.status(port.bind(Scope(local_scope_id=root)), deadline=1.0).tailnets
        if (
            len(tables) != 1 or tables[0].tailnet_id != root or tables[0].role != "authority"
            or tables[0].closed or tables[0].revision is None
        ):
            raise TailnetError("Cannot verify the withdrawn attachment.", code="AUTHORITY_UNREACHABLE")
        return tables[0]

    current = table()
    device = receipt["deviceId"]
    member = next((row for row in current.members if row.device_id == device), None)
    if (
        member is None or device == current.authority_device_id
        or (member.owner, member.master_public, member.server_public)
        != (receipt["owner"], receipt["masterPublic"], receipt["serverPublic"])
    ):
        raise TailnetError("Withdrawn attachment identity changed.", code="MEMBER_CONFLICT")
    if member.state == "active":
        authority = next(
            (row for row in current.members if row.device_id == current.authority_device_id and row.state == "active"),
            None,
        )
        if authority is None or member.client_public_by_server.get(authority.server_public) != receipt["peer"]:
            raise TailnetError("Withdrawn attachment peer changed.", code="MEMBER_CONFLICT")
        if device in planned:
            return None
        port.revoke_withdrawn_device(root, device, current.revision, Op(f"{operation}-{current.revision}", deadline=1.0))
        current = table()
    if not any(
        row.device_id == device and row.state == "tombstone"
        and (row.owner, row.master_public, row.server_public)
        == (receipt["owner"], receipt["masterPublic"], receipt["serverPublic"])
        for row in current.members
    ):
        raise TailnetError("Withdrawn attachment is still active.", code="AUTHORITY_UNREACHABLE")
    return current.revision if device not in planned else None


def withdraw_seat_grants(home, port, target: Binding, rows, *, now_ms, planned=(), removal_id=None):
    """Withdraw exact generations, returning a revision if an extra root device was settled."""
    from ..service import OrgNetworkError

    root, space = target.tailnet_id, target.local_scope_id
    settled_revision = None
    for row in rows:
        if row.get("seatWithdrawal") == "complete" and not (
            removal_id is not None and row.get("withdrawalRemovalId") == removal_id and row.get("extraRootAttachment")
        ):
            continue
        try:
            if not root:
                raise TailnetError("Cannot verify the seat scope.", code="AUTHORITY_UNREACHABLE")
            invite_id = row.get("storedInviteId") or _recover_invite_id(port, target, row, now_ms)
            row = write_issuance_state(
                home, {**row, "storedInviteId": invite_id, "seatWithdrawal": "pending", "withdrawalRemovalId": removal_id},
            )
            revision = None
            if invite_id is not None:
                receipt = port.withdraw_invitation_receipt(root, invite_id, row["operationId"])
                if receipt["spaceId"] != space or (
                    receipt["deviceId"] and (
                        receipt["owner"] != row["preferredUsername"] or receipt["peer"] != row["devicePublicKey"]
                    )
                ):
                    raise TailnetError("Withdrawal receipt did not match the seat grant.", code="MEMBER_CONFLICT")
                if target.owns_network and receipt["deviceId"]:
                    revision = _settle_root_device(
                        port, root, receipt, f"seat-revoke-{row['operationId']}", planned,
                    )
            write_issuance_state(home, {
                **row, "seatWithdrawal": "complete", "extraRootAttachment": revision is not None,
            })
            if revision is not None:
                settled_revision = revision
        except (OrgNetworkError, TailnetError) as error:
            code = error.code if error.code in (
                ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT, "MEMBER_CONFLICT", "REVISION_CONFLICT",
            ) else "AUTHORITY_UNREACHABLE"
            raise OrgNetworkError(code, "Could not settle the seat invitation. Retry removal.") from error
    return settled_revision


__all__ = ["withdraw_seat_grants"]
