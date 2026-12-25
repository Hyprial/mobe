"""Assemble the organization roster rows at the authority device from local data.

One row per device of one root network, the same for every requester. The
device identity, state, signing key and ``admission`` come from the sidecar
evidence alone and are always present. ``RosterDevice.admission`` is not part of
the row: it is the invitation of the device's root grant, kept beside the row as
evidence for the signer. So is ``RosterDevice.root_seat``: "held", "none" or
"unknown", whether the username of the device still has a seat in the root
directory, independent of ``read``, so that a removed device and a removed
person can be told apart. "none" needs the row that a removal leaves behind; a
missing row proves nothing. Nothing here versions, signs, stores or sends anything.

``RosterContent.read`` holds the organization spaces whose seats were fully
proven in both readings, ``deleted`` those recorded as deleted, and
``row.spaces`` lists only spaces in ``read``. The caller computes a row's new
spaces as ``row.spaces + (old spaces - read - deleted)``: a space in neither set
is unknown and keeps the old answer. ``uid`` None while the root space is not in
``read`` means unknown, not "no account". A removed device always has empty
spaces, whatever could be read.

A device admitted without an account keeps ``uid`` None and empty spaces even
after its account is on record (``account_records``), although ``dm_roster``
then lists it: the sidecar evidence omits invitations without an account, so
there is no grant here that the record could complete. Until the evidence
carries them, an empty row does not prove that a device has no account, and
``dm_roster`` cannot be replaced by these rows for such devices.

The evidence is read twice and must agree; only the lease may differ. A space
that cannot be read or proven never refuses the call.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from mobe.core.runtime.ports import Scope, StorageError
from mobe.identity import org_from_space_name
from mobe.kernel import canonical_user_uri, is_user_id_segment

from ..org_admission import _read_org_meta_strict
from .dm_roster import _Admissions, _local, _require, published_seats
from .seats import UNREADABLE

_SPACE_UNREADABLE = (*UNREADABLE, StorageError)


@dataclass(frozen=True)
class RosterRow:
    """Field names are the wire names of the row."""

    v: int
    org: str
    device: str
    uid: str | None
    deviceUid: str | None
    masterPublic: str | None
    serverPublic: str | None
    signingPublic: str | None
    spaces: tuple[str, ...]
    state: str


@dataclass(frozen=True)
class RosterDevice:
    row: RosterRow
    admission: str | None
    root_seat: str


@dataclass(frozen=True)
class RosterContent:
    devices: tuple[RosterDevice, ...]
    read: tuple[str, ...]
    deleted: tuple[str, ...]


class _SpaceAdmissions(_Admissions):
    """The admission search for one space, noting an unreadable record that left a seat unproven."""

    doubts = 0
    cause: Exception | None = None

    def unreadable(self, record: str, error: Exception) -> None:
        self.doubts += 1
        self.cause = error
        super().unreadable(record, error)

    def prove(self, scope, row, seat) -> bool:
        before = self.doubts
        proven = super().prove(scope, row, seat)
        if proven:
            self.doubts = before
        return proven


def _unread(app, space_id: str, error: Exception) -> None:
    """Warn once each time a space becomes unreadable; a full read forgets it."""
    reported = app.__dict__.setdefault("_unreadable_roster_spaces", set())
    if space_id not in reported:
        reported.add(space_id)
        app._log("warn", "org", "org.roster.space-unreadable", space=space_id, errorType=type(error).__name__)


def _network_spaces(app, fs, root: str) -> tuple[tuple[str, ...], frozenset[str]]:
    """Organization spaces that may belong to this network, and those recorded as deleted."""
    owner = canonical_user_uri(app.owner.removeprefix("user:"))
    candidates, deleted = {root}, set()
    for space in fs.spaces():
        space_id = space.space_id
        if space.owner != owner or org_from_space_name(space.name, space_id=space_id) is None:
            continue
        try:
            meta = _read_org_meta_strict(fs, space_id, missing_code="MEMBER_CONFLICT")
        except _SPACE_UNREADABLE as error:
            _unread(app, space_id, error)
            continue
        if meta.get("state") == "deleted":
            deleted.add(space_id)
        elif meta.get("tailnetId") == root or (
            meta.get("tailnetId") is None
            and (meta.get("parent") is not None or meta.get("parentSpaceId") is not None)
        ):
            candidates.add(space_id)
    return tuple(sorted(candidates - deleted)), frozenset(deleted)


def _root_directory(app, fs, root: str) -> tuple[frozenset[str], frozenset[str]] | None:
    """Principals with a root seat and those recorded as removed; None if unread or not ours."""
    try:
        directory = fs.read_space_members(root)
    except _SPACE_UNREADABLE:
        return None
    if directory.owner != canonical_user_uri(app.owner.removeprefix("user:")) or not directory.revision:
        return None
    active = {row.principal for row in directory.rows if row.removed_at is None}
    older = any(is_user_id_segment(principal.removeprefix("user:")) for principal in active)
    removed = set() if older else {row.principal for row in directory.rows if row.removed_at is not None}
    return frozenset(active | {directory.owner}), frozenset(removed)


def _root_seat(owner: object, directory: tuple[frozenset[str], frozenset[str]] | None) -> str:
    if directory is None or not isinstance(owner, str):
        return "unknown"
    try:
        principal = canonical_user_uri(owner)
    except ValueError:
        return "unknown"
    holders, removed = directory
    if principal in holders:
        return "held"
    return "none" if principal in removed else "unknown"


def _signing_keys(rows) -> dict[str, tuple[str, str]]:
    fields = {"deviceId", "deviceUid", "publicKey"}
    _require(all(
        isinstance(row, dict) and set(row) == fields
        and all(isinstance(row[k], str) and row[k] for k in fields)
        for row in rows
    ))
    keys = {row["deviceId"]: (row["deviceUid"], row["publicKey"]) for row in rows}
    _require(all(len({row[k] for row in rows}) == len(rows) for k in fields))
    return keys


def _devices(root: str, evidence: dict, published: dict, directories: tuple) -> tuple[RosterDevice, ...]:
    members = {row["deviceId"]: row for row in evidence["members"]}
    _require(
        len(members) == len(evidence["members"])
        and all(row["state"] in ("active", "tombstone") for row in members.values())
    )
    active = {device for device, row in members.items() if row["state"] == "active"}
    keys = _signing_keys(evidence["signingKeys"])
    _require(set(keys) <= active)
    accounts: dict[str, set[str]] = {}
    spaces: dict[str, list[str]] = {}
    for space_id, publication in sorted(published.items()):
        for seat in publication["seats"]:
            _require(seat["deviceId"] in active)
            accounts.setdefault(seat["deviceId"], set()).add(seat["uid"])
            spaces.setdefault(seat["deviceId"], []).append(space_id)
    _require(all(len(found) == 1 for found in accounts.values()))
    root_grants = [
        decision for grant in evidence["query"]["grants"]
        if (decision := grant["decision"])["spaceId"] == root
    ]
    admissions = {grant["deviceId"]: grant["inviteId"] for grant in root_grants}
    _require(len(admissions) == len(root_grants))
    result = []
    for device, member in sorted(members.items()):
        live = device in active
        identity = {k: member.get(k) for k in ("masterPublic", "serverPublic")}
        _require(not live or all(identity.values()))
        device_uid, signing = keys.get(device, (None, None))
        row = RosterRow(
            v=1, org=root, device=device,
            uid=next(iter(accounts[device])) if device in spaces else None,
            deviceUid=device_uid, **identity, signingPublic=signing,
            spaces=tuple(spaces.get(device, ())), state="active" if live else "removed",
        )
        own = device == evidence["authority"]["deviceId"]
        seats = {_root_seat(member.get("owner"), directory) for directory in directories}
        result.append(RosterDevice(
            row, admissions.get(device) if live and not own else None,
            seats.pop() if len(seats) == 1 else "unknown",
        ))
    return tuple(result)


def _publication(app, home, root: str, space_id: str, query: dict) -> dict | None:
    admissions = _SpaceAdmissions(app, home)
    try:
        publication = published_seats(app, home, root, space_id, query, admissions)
    except _SPACE_UNREADABLE as error:
        _unread(app, space_id, error)
        return None
    if admissions.doubts:
        _unread(app, space_id, admissions.cause)
        return None
    return publication


def _reading(app, home, service, target) -> tuple[dict, dict, frozenset[str], tuple | None]:
    evidence = dict(service.read_org_evidence(target))
    evidence.pop("leaseRemainingSeconds", None)
    root = target.tailnet_id
    _, device = _local(app, home)
    _require(
        evidence["role"] == "authority" and evidence["authority"] == device
        and evidence["tailnetId"] == root and evidence["spaceId"] == root
    )
    query = evidence["query"]
    _require(
        query["authority"] == device and type(query["tailnetRevision"]) is int
        and 0 < query["tailnetRevision"] < 2**53 and evidence["revision"] == query["tailnetRevision"]
        and all(grant["decision"]["tailnetId"] == root for grant in query["grants"])
    )
    fs = app._orgfs_runtime.facade
    directory = _root_directory(app, fs, root)
    candidates, deleted = _network_spaces(app, fs, root)
    published = {
        space_id: publication for space_id in candidates
        if (publication := _publication(app, home, root, space_id, query)) is not None
    }
    return evidence, published, deleted, directory


def org_roster_devices(app, tailnet_id: str) -> RosterContent:
    """Return every device of the network sorted by id, or raise; authority device only."""
    home = Path(app.mobe_home)
    service = app._tailnet_service
    target = service.bind(Scope(local_scope_id=tailnet_id, tailnet_id=tailnet_id, owns_network=True))
    evidence, published, deleted, directory = _reading(app, home, service, target)
    again, republished, still_deleted, directory_again = _reading(app, home, service, target)
    _require(evidence == again)
    agreed = {
        space_id: publication for space_id, publication in published.items()
        if republished.get(space_id) == publication
    }
    app.__dict__.get("_unreadable_roster_spaces", set()).difference_update(agreed)
    return RosterContent(
        _devices(tailnet_id, evidence, agreed, (directory, directory_again)),
        tuple(sorted(agreed)), tuple(sorted(deleted & still_deleted)),
    )
