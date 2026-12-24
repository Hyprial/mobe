"""Assemble the organization roster rows at the authority device from local data.

One row per device of one root network, the same for every requester: the
account its seats prove, the identity the sidecar holds, the signing key the
device handed over, and the organization spaces of the network where its seat is
proven. ``RosterDevice.admission`` is not part of the row: it is the invitation
of the device's root grant, kept beside the row as evidence for the signer.
Nothing here versions, signs, stores or sends anything.

The evidence and the seats are read twice and must agree; only the lease may
differ. A space that cannot be read or proven refuses the whole call. Only
organizations recorded as deleted are left out.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from mobe.core.runtime.ports import Scope
from mobe.identity import org_from_space_name

from ..org_admission import _read_org_meta_strict
from .dm_roster import _Admissions, _local, _require, published_seats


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


def _network_spaces(fs, root: str) -> tuple[tuple[str, ...], frozenset[str]]:
    """Organization directory spaces of this network: the live ones and the deleted ones."""
    _require(not fs.has_refused_space())
    spaces = {space.space_id: space for space in fs.spaces()}
    _require(root in spaces)
    live, deleted = [], set()
    for space_id, space in spaces.items():
        if space.owner != spaces[root].owner or org_from_space_name(space.name, space_id=space_id) is None:
            continue
        meta = _read_org_meta_strict(fs, space_id, missing_code="MEMBER_CONFLICT")
        if meta.get("state") == "deleted":
            deleted.add(space_id)
        elif space_id == root or meta.get("tailnetId") == root:
            live.append(space_id)
        else:
            _require(
                meta.get("tailnetId") is not None
                or (meta.get("parent") is None and meta.get("parentSpaceId") is None)
            )
    _require(root in live)
    return tuple(sorted(live)), frozenset(deleted)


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


def _devices(root: str, evidence: dict, published: dict, grants: list) -> tuple[RosterDevice, ...]:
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
    for space_id, publication in published.items():
        for seat in publication["seats"]:
            _require(seat["deviceId"] in active)
            accounts.setdefault(seat["deviceId"], set()).add(seat["uid"])
            spaces.setdefault(seat["deviceId"], []).append(space_id)
    for grant in grants:
        accounts.setdefault(grant["deviceId"], set()).add("u." + grant["boundSubject"])
    _require(all(len(found) == 1 for found in accounts.values()))
    root_grants = [grant for grant in grants if grant["spaceId"] == root]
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
        result.append(RosterDevice(row, admissions.get(device) if live and not own else None))
    return tuple(result)


def _reading(app, home, service, target, admissions):
    evidence = dict(service.read_org_evidence(target))
    evidence.pop("leaseRemainingSeconds", None)
    root = target.tailnet_id
    _, device = _local(app, home)
    _require(
        evidence["role"] == "authority" and evidence["authority"] == device
        and evidence["tailnetId"] == root and evidence["spaceId"] == root
        and evidence["revision"] == evidence["query"]["tailnetRevision"]
    )
    live, deleted = _network_spaces(app._orgfs_runtime.facade, root)
    published = {
        space_id: published_seats(app, home, root, space_id, evidence["query"], admissions)
        for space_id in live
    }
    grants = [
        decision for grant in evidence["query"]["grants"]
        if (decision := grant["decision"])["spaceId"] not in deleted
    ]
    _require(all(grant["spaceId"] in published for grant in grants))
    return evidence, published, _devices(root, evidence, published, grants)


def org_roster_devices(app, tailnet_id: str) -> tuple[RosterDevice, ...]:
    """Return every device of the network sorted by id, or raise; authority device only."""
    home = Path(app.mobe_home)
    service = app._tailnet_service
    target = service.bind(Scope(local_scope_id=tailnet_id, tailnet_id=tailnet_id, owns_network=True))
    args = (app, home, service, target, _Admissions(app, home))
    first = _reading(*args)
    _require(first == _reading(*args))
    return first[-1]
