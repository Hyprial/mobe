"""Record the account of a device that was admitted without one, from its own account proof.

The device asks through the request mailbox of its root organization. The proof
names its account, username and client key. Every admission of that very device
in the network gets the account: the root organization first, then each sub
organization it already joined. Nothing is invited, and no seat, role, key or
earlier record changes. The caller has verified the proof.

This runs on the mailbox worker. Every sidecar call has its own limit, and
reading the invitations has one for all pages; past it the request stays pending.
"""

from __future__ import annotations

from itertools import groupby
from pathlib import Path
import time
from typing import Any

from mobe.core.domain.cells.kinds.org.interface import mailbox_space_lock
from mobe.core.runtime.ports import Scope, TailnetError
from mobe.kernel import canonical_user_uri

from ..org_admission import _AdmitFailure, serialized_redemption
from . import _authority, _current_member
from .seats import UNREADABLE, admitted_account, read_admission, verified_seat_version, write_account_record

_STATUS_SECONDS = 2.0
_READ_SECONDS = 10.0


def _admissions(app: Any, tailnet_id: str, owner: str, peer: str) -> list[dict[str, Any]]:
    """The redeemed invitations of the active device with this owner and client key, root first."""
    service = app._tailnet_service
    ends = time.monotonic() + _READ_SECONDS
    tables = service.status(service.bind(Scope(local_scope_id=tailnet_id)), deadline=_STATUS_SECONDS).tailnets
    if len(tables) != 1 or tables[0].tailnet_id != tailnet_id or _authority(tables[0]) is None:
        raise _AdmitFailure("AUTHORITY_UNREACHABLE")
    found, after = [], ""
    while time.monotonic() < ends:
        rows, after = service.invitation_decisions(tailnet_id, after)
        found += [
            row for row in rows
            if row["state"] == "redeemed" and row["owner"] == owner and row["peer"] == peer
            and (member := _current_member(tables[0], row)) is not None and member.state == "active"
        ]
        if not after:
            return sorted(found, key=lambda row: (row["spaceId"] != tailnet_id, row["spaceId"]))
    raise _AdmitFailure("AUTHORITY_UNREACHABLE")


def _record(app: Any, row: dict[str, Any], subject: str) -> None:
    home, space, principal = Path(app.mobe_home), row["spaceId"], canonical_user_uri(row["owner"])
    with mailbox_space_lock(home, space), serialized_redemption(home, space, row["inviteId"], principal):
        _, admission = read_admission(home, space, row["inviteId"])
        if (
            admission is None or admission["state"] != "completed" or admission.get("boundSubject")
            or admission["uid"] != principal or admission.get("generation", row["generation"]) != row["generation"]
            or any(admission[key] != row[key] for key in ("tailnetId", "peer", "deviceId"))
        ):
            raise _AdmitFailure("MEMBER_CONFLICT")
        saved = admitted_account(home, admission)
        seat = verified_seat_version(
            app, space_id=space, tailnet_id=row["tailnetId"], owner=row["owner"], verified_sub=subject,
        )
        if seat is None:
            raise _AdmitFailure("MEMBER_REVOKED")
        if any(seat[key] != admission[key] for key in ("aclSpaceId", "dirAddedAt", "aclAddedAt")):
            raise _AdmitFailure("MEMBER_CONFLICT")
        if saved is None:
            write_account_record(home, admission, subject)


def _record_space(app: Any, rows: list[dict[str, Any]], subject: str) -> str:
    """One organization; an earlier admission of the same device may still be listed beside the current one."""
    bound = {row["boundSubject"] for row in rows if row.get("boundSubject")}
    if bound:
        return "" if bound == {subject} else "MEMBER_CONFLICT"
    code = "MEMBER_CONFLICT"
    for row in rows:
        try:
            _record(app, row, subject)
            return ""
        except _AdmitFailure as error:
            if error.code == "AUTHORITY_UNREACHABLE":
                raise
            code = error.code
    return code


def record_account(
    app: Any, *, tailnet_id: str, owner: str, verified_sub: str, device_public_key: str,
) -> str:
    """Return "" once the device has its account on record, or the code of the refusal.

    ``AUTHORITY_UNREACHABLE`` means that the answer is not known now; asking again
    is safe. A sub organization that refuses is skipped and logged.
    """
    try:
        rows = _admissions(app, tailnet_id, owner, device_public_key)
        if not rows or rows[0]["spaceId"] != tailnet_id:
            return "MEMBER_UNKNOWN"
        for space, admissions in groupby(rows, key=lambda row: row["spaceId"]):
            code = _record_space(app, list(admissions), verified_sub)
            if code and space == tailnet_id:
                return code
            if code:
                app._log("warn", "org", "org.account_record.refused", spaceId=space, code=code)
        return ""
    except _AdmitFailure as error:
        return error.code
    except (*UNREADABLE, TailnetError):
        return "AUTHORITY_UNREACHABLE"
