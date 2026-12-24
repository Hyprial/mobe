"""The authority device assembles organization roster rows from its own evidence."""

from copy import deepcopy
from dataclasses import asdict
import json

import pytest

from mobe.core.app.application.netendpoints.org_admission import _AdmitFailure
from mobe.core.app.application.netendpoints.reconciliation import roster_content
from mobe.core.edge.services.forwarding import ForwardingSidecarError
from mobe.identity import ORG_META_DOC
from tests.daemon.forwarding.membership.budgets.test_timeouts import fake_wire
from tests.daemon.org.cell_actor.test_org_cell_actor import ALICE_OWNER, ALICE_UID
from tests.support.tailnet_membership import key, member

from .. import test_dm_roster as dm_tests
from ..test_member_admit_callback import BOB_UID, _create_bound_org

authority = dm_tests.authority


def _signing(device):
    return {"deviceId": device, "deviceUid": "du-" + device, "publicKey": key("signing-" + device)}


def _member_row(device, state="active"):
    return {**{k: device[k] for k in ("deviceId", "owner", "masterPublic", "serverPublic")},
            "state": state, "revision": 1}


def _evidence(app, root, query, *, extra=(), removed=(), signing=("node-b",)):
    local = member(ALICE_OWNER, app.node_id)
    devices = {app.node_id: local}
    devices |= {g["decision"]["deviceId"]: g["decision"] for g in query["grants"]}
    devices |= {device: member("carol", device) for device in (*extra, *removed)}
    return {
        "tailnetId": root, "spaceId": root, "role": "authority", "revision": query["tailnetRevision"],
        "leaseRemainingSeconds": None, "authority": dm_tests._identity(local),
        "members": [
            _member_row(devices[node], "tombstone" if node in removed else "active") for node in sorted(devices)
        ],
        "query": deepcopy(query), "signingKeys": [_signing(node) for node in sorted(signing)],
    }


def _answer(app, *replies):
    calls = []

    def request(op, params, *, deadline):
        calls.append((op, params))
        return deepcopy(replies[min(len(calls), len(replies)) - 1])

    app._tailnet_service._rpc.request = request
    return calls


def _devices(app, root):
    return {entry.row.device: entry for entry in roster_content.org_roster_devices(app, root)}


def _child(app, root, name="group-child"):
    return _create_bound_org(app, name, parent="group-dm", parent_space_id=root, tailnet_id=root)


def _join_child(app, root, query, child):
    remote = member("bob", "node-b")
    remote["clientPublicByServer"][query["authority"]["serverPublic"]] = key("peer")
    dm_tests._grant(app, query, root, child, remote)


def _set_meta(app, space, **changes):
    fs = app._orgfs_runtime.facade
    raw = fs.read_text(space, ORG_META_DOC)
    meta = json.loads(raw[0] if isinstance(raw, tuple) else raw)
    fs.write_text(space, ORG_META_DOC, json.dumps({**meta, **changes}, sort_keys=True))


def test_one_row_per_device(authority):
    app, root, acl, query = authority
    fs = app._orgfs_runtime.facade
    before = [fs.read_space_members(space) for space in (root, acl)]
    evidence = _evidence(
        app, root, query, extra=("node-z",), removed=("node-r",), signing=("node-b", "node-z"),
    )
    calls = _answer(app, evidence)
    entries = roster_content.org_roster_devices(app, root)

    def row(node, owner, **fields):
        device = member(owner, node)
        return {
            "v": 1, "org": root, "device": node, "uid": None, "deviceUid": None,
            "masterPublic": device["masterPublic"], "serverPublic": device["serverPublic"],
            "signingPublic": None, "spaces": (), "state": "active",
        } | fields

    assert [(asdict(entry.row), entry.admission) for entry in entries] == [
        (row(app.node_id, ALICE_OWNER, uid=f"u.{ALICE_UID}", spaces=(root,)), None),
        (row("node-b", "bob", uid=BOB_UID, spaces=(root,), deviceUid="du-node-b",
             signingPublic=_signing("node-b")["publicKey"]), "i-node-b" + root),
        (row("node-r", "carol", state="removed"), None),
        (row("node-z", "carol", deviceUid="du-node-z", signingPublic=_signing("node-z")["publicKey"]), None),
    ]
    assert calls == [("org-roster-evidence", {"tailnetId": root, "spaceId": root})] * 2
    assert before == [fs.read_space_members(space) for space in (root, acl)]


def test_admission_follows_the_root_invitation_even_without_a_seat(authority):
    app, root, _, query = authority
    query["grants"][0]["decision"]["inviteId"] = "i-again"
    _answer(app, _evidence(app, root, query))
    entry = _devices(app, root)["node-b"]
    assert (entry.admission, entry.row.uid, entry.row.spaces) == ("i-again", None, ())


def test_two_root_grants_for_a_device_refuse(authority):
    app, root, _, query = authority
    again = deepcopy(query["grants"][0])
    again["decision"]["inviteId"] = "i-again"
    query["grants"].append(again)
    _answer(app, _evidence(app, root, query))
    with pytest.raises(_AdmitFailure):
        _devices(app, root)


def test_spaces_match_the_old_roster_across_the_network(authority):
    app, root, _, query = authority
    child, _ = _child(app, root)

    def compare():
        _answer(app, _evidence(app, root, query))
        entries = _devices(app, root)
        for space in (root, child):
            old = dm_tests._read(app, root, space, query, app.node_id)["seats"]
            assert {(e.row.device, e.row.uid) for e in entries.values() if space in e.row.spaces} == {
                (seat["deviceId"], seat["uid"]) for seat in old
            }
        return entries

    both = tuple(sorted((root, child)))
    before = compare()
    assert (before[app.node_id].row.spaces, before["node-b"].row.spaces) == (both, (root,))
    _join_child(app, root, query, child)
    assert compare()["node-b"].row.spaces == both
    query["grants"].pop(0)
    after = compare()["node-b"]
    assert (after.row.uid, after.row.spaces, after.admission) == (None, (), None)


def test_spaces_that_prove_different_accounts_for_a_device_refuse(authority, monkeypatch):
    app, root, _, query = authority
    child, _ = _child(app, root)
    _join_child(app, root, query, child)
    publish = roster_content.published_seats

    def disagreeing(app, home, tailnet_id, space_id, *args):
        publication = publish(app, home, tailnet_id, space_id, *args)
        if space_id == child:
            publication["seats"] = [seat | {"uid": "u.other"} for seat in publication["seats"]]
        return publication

    monkeypatch.setattr(roster_content, "published_seats", disagreeing)
    _answer(app, _evidence(app, root, query))
    with pytest.raises(_AdmitFailure):
        _devices(app, root)


def test_a_deleted_child_organization_and_its_grants_are_left_out(authority):
    app, root, _, query = authority
    child, _ = _child(app, root)
    _join_child(app, root, query, child)
    _set_meta(app, child, state="deleted")
    _answer(app, _evidence(app, root, query))
    assert {e.row.spaces for e in _devices(app, root).values()} == {(root,)}


def test_an_organization_of_another_network_is_left_out(authority):
    app, root, _, query = authority
    _create_bound_org(app, "group-other")
    _answer(app, _evidence(app, root, query))
    assert {e.row.spaces for e in _devices(app, root).values()} == {(root,)}


@pytest.mark.parametrize("damage", ["partial", "unreadable", "no-network", "wrong-parent", "refused", "unknown-grant"])
def test_a_space_that_cannot_be_proven_refuses_the_whole_call(authority, monkeypatch, damage):
    app, root, _, query = authority
    child, _ = _child(app, root)
    fs = app._orgfs_runtime.facade
    if damage == "partial":
        _set_meta(app, child, state="partial")
    elif damage == "unreadable":
        fs.write_text(child, ORG_META_DOC, "{")
    elif damage == "no-network":
        _set_meta(app, child, tailnetId=None)
    elif damage == "wrong-parent":
        _set_meta(app, child, parentSpaceId="missing")
    elif damage == "refused":
        monkeypatch.setattr(fs, "has_refused_space", lambda space_id=None: True)
    else:
        lost = deepcopy(query["grants"][0])
        lost["decision"].update(spaceId="missing", inviteId="i-lost")
        query["grants"].append(lost)
    _answer(app, _evidence(app, root, query))
    with pytest.raises(_AdmitFailure):
        _devices(app, root)


@pytest.mark.parametrize("change", ["member-role", "other-authority"])
def test_only_the_authority_device_assembles_rows(authority, change):
    app, root, _, query = authority
    evidence = _evidence(app, root, query)
    if change == "member-role":
        evidence.update(role="member", leaseRemainingSeconds=290)
        del evidence["query"], evidence["signingKeys"]
    else:
        evidence["authority"] = evidence["query"]["authority"] = dm_tests._identity(member("bob", "node-b"))
    _answer(app, evidence)
    with pytest.raises(_AdmitFailure) as refused:
        _devices(app, root)
    assert refused.value.code == "MEMBER_CONFLICT"


@pytest.mark.parametrize("change", ["revision", "members", "signingKeys", "query"])
def test_evidence_that_changes_between_readings_refuses(authority, change):
    app, root, _, query = authority
    first = _evidence(app, root, query)
    second = deepcopy(first)
    if change == "revision":
        second["revision"] = second["query"]["tailnetRevision"] = 2
    elif change == "members":
        second["members"][1]["revision"] = 2
    elif change == "signingKeys":
        second["signingKeys"] = [_signing("node-b") | {"publicKey": key("replaced")}]
    else:
        second["query"]["grants"] = []
    _answer(app, first, second)
    with pytest.raises(_AdmitFailure):
        _devices(app, root)


def test_the_lease_is_not_part_of_the_comparison(authority):
    app, root, _, query = authority
    first = _evidence(app, root, query)
    _answer(app, first, first | {"leaseRemainingSeconds": 5})
    assert len(_devices(app, root)) == 2


def test_seats_that_change_between_readings_refuse(authority, monkeypatch):
    app, root, acl, query = authority
    _answer(app, _evidence(app, root, query))
    publish, readings = roster_content.published_seats, []

    def removed_after_the_first(*args):
        readings.append(publish(*args))
        if len(readings) == 1:
            app._orgfs_runtime.facade.remove_member(acl, "user:bob")
        return readings[-1]

    monkeypatch.setattr(roster_content, "published_seats", removed_after_the_first)
    with pytest.raises(_AdmitFailure):
        _devices(app, root)
    assert len(readings) == 2


@pytest.mark.parametrize("rows", [
    [_signing("node-b"), _signing("node-a") | {"publicKey": _signing("node-b")["publicKey"]}],
    [_signing("node-b"), _signing("node-a") | {"deviceUid": "du-node-b"}],
    [_signing("node-b"), _signing("node-b") | {"publicKey": key("second"), "deviceUid": "du-second"}],
    [_signing("node-unknown")],
    [_signing("node-r")],
    [{"deviceId": "node-b", "publicKey": key("signing-node-b")}],
], ids=["shared-key", "shared-device-uid", "repeated-device", "unknown-device", "removed-device", "malformed"])
def test_ambiguous_signing_keys_refuse_the_whole_call(authority, rows):
    app, root, _, query = authority
    _answer(app, _evidence(app, root, query, removed=("node-r",)) | {"signingKeys": rows})
    with pytest.raises(_AdmitFailure):
        _devices(app, root)


@pytest.mark.parametrize("damage", ["seated-device-removed", "repeated-member", "unknown-state", "no-public-key"])
def test_inconsistent_members_refuse(authority, damage):
    app, root, _, query = authority
    evidence = _evidence(app, root, query, extra=("node-z",))
    if damage == "seated-device-removed":
        evidence["members"][1]["state"] = "tombstone"
        evidence["signingKeys"] = []
    elif damage == "repeated-member":
        evidence["members"].append(evidence["members"][1])
    elif damage == "unknown-state":
        evidence["members"][2]["state"] = "pending"
    else:
        evidence["members"][2]["serverPublic"] = ""
    _answer(app, evidence)
    with pytest.raises(_AdmitFailure):
        _devices(app, root)


def test_a_sidecar_without_local_evidence_asks_for_an_upgrade(authority, monkeypatch):
    app, root, _, _ = authority
    client = fake_wire(monkeypatch, [])
    sent = []
    client._send = sent.append
    app._forwarding_supervisor = client
    with pytest.raises(ForwardingSidecarError) as refused:
        _devices(app, root)
    assert refused.value.code == "PEER_UPGRADE_REQUIRED"
    assert sent == []
