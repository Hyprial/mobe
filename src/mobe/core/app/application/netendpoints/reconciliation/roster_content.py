"""Assemble organization roster content at the authority device from local data.

The content is the same for every requester: the verified seats, each with the
device identity the sidecar holds and the signing key that device handed over,
or None. Nothing here versions, signs, stores or sends it. The evidence and the
seats are both read twice and must agree; only the lease may differ.
"""

from __future__ import annotations

from pathlib import Path

from mobe.core.runtime.ports import Scope

from .dm_roster import _Admissions, _local, _require, published_seats


def _signing_keys(rows) -> dict[str, str]:
    fields = {"deviceId", "deviceUid", "publicKey"}
    _require(all(
        isinstance(row, dict) and set(row) == fields
        and all(isinstance(row[k], str) and row[k] for k in fields)
        for row in rows
    ))
    keys = {row["deviceId"]: row["publicKey"] for row in rows}
    _require(len(keys) == len(rows) == len(set(keys.values())))
    return keys


def _content(app, home, service, target, admissions) -> tuple[dict, dict]:
    evidence = dict(service.read_org_evidence(target))
    evidence.pop("leaseRemainingSeconds", None)
    _, device = _local(app, home)
    _require(
        evidence["role"] == "authority" and evidence["authority"] == device
        and evidence["tailnetId"] == target.tailnet_id and evidence["spaceId"] == target.local_scope_id
        and evidence["revision"] == evidence["query"]["tailnetRevision"]
    )
    publication = published_seats(
        app, home, target.tailnet_id, target.local_scope_id, evidence["query"], admissions,
    )
    active = {row["deviceId"]: row for row in evidence["members"] if row["state"] == "active"}
    keys = _signing_keys(evidence["signingKeys"])
    _require(all(seat["deviceId"] in active for seat in publication["seats"]))
    members = [
        {
            **seat,
            **{k: active[seat["deviceId"]][k] for k in ("owner", "masterPublic", "serverPublic")},
            "signingPublic": keys.get(seat["deviceId"]),
        }
        for seat in publication["seats"]
    ]
    return evidence, {
        "tailnetId": target.tailnet_id, "spaceId": target.local_scope_id,
        "authorityDeviceId": device["deviceId"], "tailnetRevision": evidence["revision"],
        "scopeRevision": publication["scopeRevision"], "members": members,
    }


def org_roster_content(app, tailnet_id: str, space_id: str) -> dict:
    """Return the roster content, or raise; only the authority device can produce it."""
    home = Path(app.mobe_home)
    service = app._tailnet_service
    target = service.bind(Scope(local_scope_id=space_id, tailnet_id=tailnet_id, owns_network=space_id == tailnet_id))
    args = (app, home, service, target, _Admissions(app, home))
    first = _content(*args)
    _require(first == _content(*args))
    return first[1]
