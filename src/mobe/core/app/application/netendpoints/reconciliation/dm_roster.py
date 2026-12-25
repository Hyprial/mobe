"""Read committed organization seats for fixed-authority DM roster exchanges.

``read_listed_roster`` answers from this device alone: accounts and keys from the signed
device list, seats from the local directory. Every device in it has its own revision,
which covers only its row and this device's row. A device that does not fit is left out
and does not disturb the others. ``complete`` says that nobody else has a seat, so there
is no reason to ask the managing device.

Rows whose accounts and seats contradict each other are unknown here, also when one of them
belongs to a device that is not admitted now: the managing device is asked. Beyond that a
member has nothing to compare an account with. A seat holds only a user name, and the
account comes from the managing device alone, in the list as in the fetched roster.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any

from mobe.core.domain.cells.kinds.org.interface import read_issuance_state, signed_roster
from mobe.core.runtime.ports import Scope, SpaceMembersSnapshot
from mobe.identity import normalize_issuer, read_device_record, read_home_binding
from mobe.kernel import canonical_user_uri, is_user_id_segment

from ..org_admission import (
    _AdmitFailure,
    _index_org_spaces,
    _read_left_orgs_strict,
    _require_owner_cell_strict,
    _resolve_acl_space_strict,
    _validated_cell_org_members,
    _walk_active_org_chain,
    read_redemption_record,
    redemption_key,
)
from .seats import UNREADABLE, admitted_account, pinned_seat_subject, read_admission


_LIST_SECONDS = 5.0


def _require(condition: object) -> None:
    if not condition:
        raise _AdmitFailure("MEMBER_CONFLICT")


def _local(app, home: Path) -> tuple[str, dict[str, str]]:
    binding = read_home_binding(home, pinned_only=True)
    device = read_device_record(home)
    _require(binding is not None and device is not None)
    uid = f"u.{binding.user_id}"
    _require(
        binding.user_id == app.user_id and is_user_id_segment(uid)
        and binding.issuer == normalize_issuer(app.user_issuer)
        and binding.owner == app.owner.removeprefix("user:") == device.owner
        and app.node_id == device.device_id
    )
    return uid, {
        "deviceId": device.device_id, "owner": device.owner,
        "masterPublic": device.client_public, "serverPublic": device.server_public,
    }


@dataclass(frozen=True)
class _Directory:
    directory: SpaceMembersSnapshot
    acl: SpaceMembersSnapshot
    cell: Any = None

    def principal_for(self, added_at: str) -> str:
        matches = [r.principal for r in self.directory.rows if r.added_at == added_at and r.removed_at is None]
        _require(len(matches) == 1)
        return matches[0]

    def seat(self, principal: str) -> tuple[str, str] | None:
        rows = [row for row in self.directory.rows if row.removed_at is None]
        direct = [row for row in rows if row.principal == principal]
        permissions = [row for row in self.acl.rows if row.principal == principal and row.removed_at is None]
        if len(direct) != 1 or len(permissions) != 1:
            return None
        row, acl = direct[0], permissions[0]
        if (
            row.mode != "rw" or acl.mode not in ("rw", "ro")
            or not row.added_at or not acl.added_at
            or row.added_by != self.directory.owner or acl.added_by != self.acl.owner
            or sum(other.added_at == row.added_at for other in rows) != 1
        ):
            return None
        return row.added_at, acl.added_at


def _chain(app, home, tailnet_id, space_id, *, authority_uid=None):
    fs = app._orgfs_runtime.facade
    spaces, directories = _index_org_spaces(fs.spaces())
    chain, root = _walk_active_org_chain(
        fs, spaces, directories, spaces[space_id], left=_read_left_orgs_strict(home),
    )
    _require(root == tailnet_id)
    result = []
    for directory, meta in chain:
        acl = _resolve_acl_space_strict(fs, spaces, directory, invalid_code="INVITE_INVALID")
        direct = fs.read_space_members(directory.space_id)
        permissions = fs.read_space_members(acl.space_id)
        _require(
            direct.space_id == directory.space_id and permissions.space_id == acl.space_id
            and direct.owner == permissions.owner == directory.owner
            and direct.revision and permissions.revision
        )
        cell = None
        if authority_uid is not None:
            _require(getattr(app, "_cell_runtime", None) is not None and fs.author == directory.owner)
            cell = _require_owner_cell_strict(
                app, space_id=directory.space_id, tailnet_id=root,
                parent_space_id=meta.get("parentSpaceId"), invalid_code="INVITE_INVALID",
            )
            entries = _validated_cell_org_members(cell)
            _require(
                directory.owner == canonical_user_uri(app.owner.removeprefix("user:"))
                and entries[authority_uid]["username"] == app.owner.removeprefix("user:")
                and any(str(m.ref) == authority_uid and m.role == "owner" for m in cell.members)
                and normalize_issuer(cell.param("org.issuer")) == normalize_issuer(app.user_issuer)
            )
        result.append(_Directory(direct, permissions, cell))
    return result


def _with_recorded_accounts(home, grants, admissions):
    """Split grants into those with an account and the devices still without one.

    A device admitted without an account counts once its account is on record.
    Its seat then carries ``accountVerified``; the sidecar refuses such a device
    without that mark, so no answer about it is never taken for consent.
    """
    known, missing = [], set()
    for grant in grants:
        row = grant["decision"]
        if row.get("boundSubject"):
            known.append(grant)
            continue
        subject = None
        try:
            _, record = read_admission(home, row["spaceId"], row["inviteId"])
            subject = record and not record.get("boundSubject") and admitted_account(home, record)
        except UNREADABLE as error:
            admissions.unreadable(redemption_key(row["spaceId"], row["inviteId"]), error)
        if subject:
            known.append({**grant, "decision": {**row, "boundSubject": subject}, "recorded": True})
        else:
            missing.add(row["deviceId"])
    return known, missing


def _recorded_seat(home, scope, grant, seat, uid):
    row = grant["decision"]
    _, record = read_admission(home, row["spaceId"], row["inviteId"])
    if grant["existingMember"] or not record or not (
        record["state"] == "completed" and record["uid"] == canonical_user_uri(row["owner"])
        and record["aclSpaceId"] == scope.acl.space_id
        and (record["dirAddedAt"], record["aclAddedAt"]) == seat
        and record.get("generation", row["generation"]) == row["generation"]
        and all(record[key] == row[key] for key in ("tailnetId", "peer", "deviceId"))
    ):
        return None
    return uid, *seat


def _verified_grant(home, scope, grant, authority_uid):
    row = grant["decision"]
    space, invite = row["spaceId"], row["inviteId"]
    subject, owner = row["boundSubject"], row["owner"]
    uid = f"u.{subject}"
    principal = canonical_user_uri(owner)
    seat = scope.seat(principal)
    if not seat or not is_user_id_segment(uid) or row["state"] != "redeemed":
        return None
    for ref, entry in _validated_cell_org_members(scope.cell).items():
        if (ref.removeprefix("user:") == uid) != (entry.get("username") == owner):
            return None
    if grant.get("recorded"):
        return _recorded_seat(home, scope, grant, seat, uid)
    issuance = read_issuance_state(home, space, row["generation"])
    if not issuance or not (
        issuance.get("inviteStored") is True and issuance.get("storedInviteId") == invite
        and issuance.get("tailnetId") == row["tailnetId"] and issuance.get("sub") == subject
        and issuance.get("preferredUsername") == owner and issuance.get("devicePublicKey") == row["peer"]
        and issuance.get("aclSpaceId") == scope.acl.space_id and not issuance.get("seatWithdrawal")
    ):
        return None
    existing = issuance.get("seatVersion")
    if grant["existingMember"] is not (existing is not None):
        return None
    if existing is not None:
        is_owner = scope.directory.owner == principal
        if existing != {
            "spaceId": space, "aclSpaceId": scope.acl.space_id, "principal": principal,
            "sub": subject, "authority": scope.directory.owner,
            "dirAddedAt": None if is_owner else seat[0], "aclAddedAt": None if is_owner else seat[1],
        } or (is_owner and authority_uid != uid):
            return None
    else:
        path = home / "state" / "org" / "member-admit" / "invites" / f"{redemption_key(space, invite)}.json"
        record = read_redemption_record(path, space_id=space, invite_id=invite, decision=True)
        if not record or not (
            record["state"] == "completed" and record["uid"] == principal
            and record["aclSpaceId"] == scope.acl.space_id
            and (record["dirAddedAt"], record["aclAddedAt"]) == seat
            and all(record[k] == row[k] for k in ("generation", "tailnetId", "peer", "deviceId", "boundSubject"))
        ):
            return None
    return uid, *seat


class _Admissions:
    """The admissions on record at this authority, searched once per seat for one request.

    The first device of an account may be gone while the account keeps its
    seat; the record of its admission still proves the seat for the others.
    Both readings of a request share one search: a withdrawal removes the seat
    before it marks the record, and each reading takes the seat afresh.
    """

    def __init__(self, app, home):
        self.app, self.home = app, home
        self.found: dict[tuple, bool] = {}

    def unreadable(self, record: str, error: Exception) -> None:
        reported = self.app.__dict__.setdefault("_unreadable_admissions", set())
        if record not in reported:
            reported.add(record)
            self.app._log("warn", "org", "org.roster.admission-unreadable",
                          record=record, errorType=type(error).__name__)

    def prove(self, scope, row, seat) -> bool:
        key = (row["spaceId"], *seat)
        if key not in self.found:
            _, added, acl_added = seat
            version = {
                "spaceId": row["spaceId"], "aclSpaceId": scope.acl.space_id,
                "principal": canonical_user_uri(row["owner"]), "sub": row["boundSubject"],
                "dirAddedAt": added, "aclAddedAt": acl_added,
            }
            subject = pinned_seat_subject(self.home, version, row["owner"], unreadable=self.unreadable)
            self.found[key] = subject == row["boundSubject"]
        return self.found[key]


def _seats(home, scope, grants, uid, device, admissions, marked):
    owner_seat = scope.seat(scope.directory.owner)
    _require(owner_seat)
    current = {device["deviceId"]: (uid, *owner_seat)}
    primary = set(current.values())
    selected = [g for g in grants if g["decision"]["spaceId"] == scope.directory.space_id]
    counts = Counter(g["decision"]["deviceId"] for g in selected if not g.get("recorded"))
    for grant in sorted(selected, key=lambda g: g["existingMember"]):
        row = grant["decision"]
        node = row["deviceId"]
        _require(node != device["deviceId"] and counts[node] <= 1)
        if grant.get("recorded") and counts[node]:
            continue
        try:
            seat = _verified_grant(home, scope, grant, uid)
        except UNREADABLE as error:
            admissions.unreadable(redemption_key(row["spaceId"], row["inviteId"]), error)
            continue
        if not seat:
            continue
        if grant["existingMember"]:
            if seat not in primary and not admissions.prove(scope, row, seat):
                continue
        else:
            primary.add(seat)
        current[node] = seat
        if grant.get("recorded"):
            marked.add(node)
    return current


def published_seats(app, home, tailnet_id, space_id, query, admissions):
    uid, device = _local(app, home)
    _require(
        query["authority"] == device and type(query["tailnetRevision"]) is int
        and 0 < query["tailnetRevision"] < 2**53 and isinstance(query["grants"], list)
    )
    chain = _chain(app, home, tailnet_id, space_id, authority_uid=uid)
    grants = query["grants"]
    _require(all(g["decision"]["tailnetId"] == tailnet_id for g in grants))
    marked: set[str] = set()
    verified = [_seats(home, scope, grants, uid, device, admissions, marked) for scope in chain]
    seats = [
        {
            "deviceId": node, "uid": subject, "addedAt": added, "aclAddedAt": acl_added,
            **({"accountVerified": True} if node in marked else {}),
        }
        for node, (subject, added, acl_added) in sorted(verified[0].items())
        if all(node in rows and rows[node][0] == subject for rows in verified)
    ]
    scope_ids = {scope.directory.space_id for scope in chain}
    versions = [(s.directory.space_id, s.directory.revision, s.acl.space_id, s.acl.revision) for s in chain]
    generations = sorted(
        (d["spaceId"], d["deviceId"], d["inviteId"], d["generation"])
        for grant in grants if (d := grant["decision"])["spaceId"] in scope_ids
    )
    digest = sha256(json.dumps([versions, generations], separators=(",", ":")).encode()).hexdigest()
    return {"scopeRevision": digest, "seats": seats}


def _publication(app, home, tailnet_id, space_id, requester, query, admissions):
    grants, missing = _with_recorded_accounts(home, query["grants"], admissions)
    publication = published_seats(app, home, tailnet_id, space_id, {**query, "grants": grants}, admissions)
    _require(requester in missing or any(row["deviceId"] == requester for row in publication["seats"]))
    return publication


def serve_dm_roster(app, tailnet_id, space_id, requester, query):
    """Only committed local reads are safe on the private forwarding callback."""
    try:
        home = Path(app.mobe_home)
        args = (app, home, tailnet_id, space_id, requester, query, _Admissions(app, home))
        first = _publication(*args)
        return first if first == _publication(*args) else None
    except Exception:
        return None


def _verify_local(app, home, target, reply, table):
    uid, device = _local(app, home)
    _require(
        set(reply) == {"tailnetId", "spaceId", "authorityDeviceId", "tailnetRevision",
                       "scopeRevision", "revision", "members"}
        and reply["tailnetId"] == table.tailnet_id == target.tailnet_id
        and reply["spaceId"] == target.local_scope_id and reply["authorityDeviceId"] == table.authority_device_id
        and type(reply["tailnetRevision"]) is int and 0 < reply["tailnetRevision"] < 2**53
        and reply["tailnetRevision"] == table.revision
        and table.member_ready and table.closed is False and table.code is None
        and table.role == ("authority" if table.authority_device_id == device["deviceId"] else "member")
        and (table.role == "authority" or (table.lease_remaining_seconds or 0) > 0)
        and all(re.fullmatch("[0-9a-f]{64}", reply[k]) for k in ("scopeRevision", "revision"))
        and isinstance(reply["members"], list)
    )
    directory, *parents = _chain(app, home, target.tailnet_id, target.local_scope_id)
    by_id = {m.device_id: m for m in table.members}
    _require(len(by_id) == len(table.members))
    seen = set()
    seats = {}
    subjects = {}
    for row in reply["members"]:
        node = row["deviceId"]
        member = by_id[node]
        _require(
            set(row) == {"uid", "deviceId", "owner", "masterPublic", "serverPublic", "state",
                         "revision", "addedAt", "aclAddedAt"}
            and node not in seen and row["state"] == member.state == "active"
            and member.revision is not None and 0 < member.revision <= table.revision
            and row["revision"] == reply["revision"] and is_user_id_segment(row["uid"])
            and row["masterPublic"] == member.master_public and row["serverPublic"] == member.server_public
            and row["owner"] == member.owner
        )
        added = row["addedAt"]
        principal = directory.principal_for(added)
        _require(
            principal == canonical_user_uri(member.owner)
            and directory.seat(principal) == (added, row["aclAddedAt"])
            and all(s.seat(principal) for s in parents)
            and seats.setdefault(added, row["uid"]) == row["uid"]
            and subjects.setdefault(row["uid"], added) == added
        )
        if node == table.authority_device_id:
            _require(principal == directory.directory.owner)
        if node == device["deviceId"]:
            _require(row["uid"] == uid and all(row[k] == v for k, v in device.items()))
        seen.add(node)
    _require({table.authority_device_id, device["deviceId"]} <= seen)


def read_dm_roster(app, tailnet_id: str, space_id: str) -> dict:
    """Fetch on every use and verify the result against this home and its live roster."""
    home = Path(app.mobe_home)
    service = app._tailnet_service
    target = service.bind(Scope(local_scope_id=space_id, tailnet_id=tailnet_id, owns_network=space_id == tailnet_id))
    reply = service.fetch_dm_roster(target)
    table, = service.status(target).tailnets
    _require(service.authority_pin(target) == table.authority_device_id)
    _verify_local(app, home, target, reply, table)
    removed = table.removed_device_ids
    return dict(reply) | ({"members": [m for m in reply["members"] if m["deviceId"] not in removed]} if removed else {})


def _single(rows):
    """Leave out every device whose account has another seat here, or whose seat another account."""
    seats, accounts = {}, {}
    for row in rows:
        seats.setdefault(row["uid"], set()).add(row["addedAt"])
        accounts.setdefault(row["addedAt"], set()).add(row["uid"])
    return [row for row in rows if len(seats[row["uid"]]) == len(accounts[row["addedAt"]]) == 1]


def read_listed_roster(app, tailnet_id: str, space_id: str, *, receiving: bool = False) -> dict | None:
    """The devices for which the signed device list is enough, or None when there are none.

    ``listed`` marks a device to which this device may send so: it proved its connection
    key, so it uses the list too. With ``receiving`` the others that are admitted now are
    in as well, because such a device may already use the list towards this one.
    """
    home = Path(app.mobe_home)
    service = app._tailnet_service
    target = service.bind(Scope(local_scope_id=space_id, tailnet_id=tailnet_id, owns_network=space_id == tailnet_id))
    table, = service.status(target).tailnets
    if table.closed is not False or not (table.listed_device_ids or receiving and table.member_ready):
        return None
    _require(service.authority_pin(target) == table.authority_device_id)
    _, raws = service.read_signed_roster(target, _LIST_SECONDS)
    rows = {row["device"]: row for row in map(signed_roster.read_row, raws)}
    uid, device = _local(app, home)
    own = device["deviceId"]
    directory, *parents = _chain(app, home, tailnet_id, space_id)
    members = {m.device_id: m for m in table.members if m.state == "active"}

    def seat(member):
        principal = canonical_user_uri(member.owner)
        if member.device_id == table.authority_device_id and principal != directory.directory.owner:
            return None
        return directory.seat(principal) if all(scope.seat(principal) for scope in parents) else None

    def public(node):
        member, row = members.get(node), rows.get(node)
        place = member and seat(member)
        if not place or not row or not is_user_id_segment(row["uid"] or "") or (
            (row["masterPublic"], row["serverPublic"]) != (member.master_public, member.server_public)
        ):
            return None
        return {
            "uid": row["uid"], "deviceId": node, "owner": member.owner, "masterPublic": member.master_public,
            "serverPublic": member.server_public, "state": "active", "addedAt": place[0], "aclAddedAt": place[1],
        }

    local = public(own)
    if local is None or local["uid"] != uid or any(local[name] != value for name, value in device.items()):
        return None
    known = [local, *(public(node) for node in sorted(members.keys() & rows.keys() - {own})
                      if rows[node]["state"] == "active")]
    found = []
    for row in _single([row for row in known if row]):
        node = row["deviceId"]
        if node == own or not (table.admits(node) or node in table.listed_device_ids):
            continue
        if pair := signed_roster.pair_revision(space_id, rows[own], rows[node]):
            found.append(row | {"pair": pair, "listed": node in table.listed_device_ids})
    listed = {row["deviceId"] for row in found if row["listed"]}
    if not listed and not (receiving and found):
        return None
    others = members.keys() - listed - {own} - set(table.removed_device_ids)
    return {
        "spaceId": space_id, "tailnetId": tailnet_id, "authorityDeviceId": table.authority_device_id,
        "members": [local, *found], "complete": not any(seat(members[node]) for node in others),
    }
