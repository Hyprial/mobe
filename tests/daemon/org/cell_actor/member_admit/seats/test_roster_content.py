"""The authority device assembles organization roster content from its own evidence."""

from copy import deepcopy

import pytest

from mobe.core.app.application.netendpoints.org_admission import _AdmitFailure
from mobe.core.app.application.netendpoints.reconciliation import roster_content
from mobe.core.edge.services.forwarding import ForwardingSidecarError
from tests.daemon.forwarding.membership.budgets.test_timeouts import fake_wire
from tests.daemon.org.cell_actor.test_org_cell_actor import ALICE_OWNER, ALICE_UID
from tests.support.tailnet_membership import key, member

from ..test_dm_roster import _grant, _identity, _read, authority  # noqa: F401
from ..test_member_admit_callback import BOB_UID, _create_bound_org, _row


def _signing(device):
    return {"deviceId": device, "deviceUid": "du-" + device, "publicKey": key("signing-" + device)}


def _member_row(device):
    return {**{k: device[k] for k in ("deviceId", "owner", "masterPublic", "serverPublic")},
            "state": "active", "revision": 1}


def _evidence(app, root, space, query, *, extra=(), signing=("node-b",)):
    local = member(ALICE_OWNER, app.node_id)
    devices = {app.node_id: local}
    devices |= {g["decision"]["deviceId"]: g["decision"] for g in query["grants"]}
    devices |= {device: member("carol", device) for device in extra}
    return {
        "tailnetId": root, "spaceId": space, "role": "authority", "revision": query["tailnetRevision"],
        "leaseRemainingSeconds": None, "authority": _identity(local),
        "members": [_member_row(devices[node]) for node in sorted(devices)],
        "query": deepcopy(query), "signingKeys": [_signing(node) for node in sorted(signing)],
    }


def _answer(app, *replies):
    calls = []

    def request(op, params, *, deadline):
        calls.append((op, params))
        return deepcopy(replies[min(len(calls), len(replies)) - 1])

    app._tailnet_service._rpc.request = request
    return calls


def _content(app, root, space):
    return roster_content.org_roster_content(app, root, space)


def test_content_lists_every_seat_with_its_signing_key(authority):
    app, root, acl, query = authority
    fs = app._orgfs_runtime.facade
    before = [fs.read_space_members(space) for space in (root, acl)]
    evidence = _evidence(app, root, root, query, extra=("node-z",), signing=("node-b", "node-z"))
    calls = _answer(app, evidence)
    content = _content(app, root, root)
    assert len(content.pop("scopeRevision")) == 64
    local, remote = member(ALICE_OWNER, app.node_id), member("bob", "node-b")
    assert content == {
        "tailnetId": root, "spaceId": root, "authorityDeviceId": app.node_id, "tailnetRevision": 1,
        "members": [
            {
                "uid": uid, **_identity(device), "addedAt": _row(fs, root, principal).added_at,
                "aclAddedAt": _row(fs, acl, principal).added_at, "signingPublic": signing,
            }
            for uid, device, principal, signing in (
                (f"u.{ALICE_UID}", local, f"user:{ALICE_OWNER}", None),
                (BOB_UID, remote, "user:bob", _signing("node-b")["publicKey"]),
            )
        ],
    }
    assert calls == [("org-roster-evidence", {"tailnetId": root, "spaceId": root})] * 2
    assert before == [fs.read_space_members(space) for space in (root, acl)]


def test_old_roster_and_content_agree_on_the_seats(authority):
    app, root, _, query = authority
    child, _ = _create_bound_org(app, "group-child", parent="group-dm", parent_space_id=root, tailnet_id=root)

    def compare(space):
        old = _read(app, root, space, query, app.node_id)
        _answer(app, _evidence(app, root, space, query))
        content = _content(app, root, space)
        assert content["scopeRevision"] == old["scopeRevision"]
        assert [
            {k: row[k] for k in ("deviceId", "uid", "addedAt", "aclAddedAt")} for row in content["members"]
        ] == old["seats"]
        return content

    assert len(compare(root)["members"]) == 2
    assert [row["deviceId"] for row in compare(child)["members"]] == [app.node_id]
    remote = member("bob", "node-b")
    remote["clientPublicByServer"][query["authority"]["serverPublic"]] = key("peer")
    _grant(app, query, root, child, remote)
    assert len(compare(child)["members"]) == 2


@pytest.mark.parametrize("change", ["member-role", "other-authority"])
def test_only_the_authority_device_assembles_content(authority, change):
    app, root, _, query = authority
    evidence = _evidence(app, root, root, query)
    if change == "member-role":
        evidence.update(role="member", leaseRemainingSeconds=290)
        del evidence["query"], evidence["signingKeys"]
    else:
        evidence["authority"] = evidence["query"]["authority"] = _identity(member("bob", "node-b"))
    _answer(app, evidence)
    with pytest.raises(_AdmitFailure) as refused:
        _content(app, root, root)
    assert refused.value.code == "MEMBER_CONFLICT"


@pytest.mark.parametrize("change", ["revision", "members", "signingKeys", "query"])
def test_evidence_that_changes_between_readings_refuses(authority, change):
    app, root, _, query = authority
    first = _evidence(app, root, root, query)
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
        _content(app, root, root)


def test_the_lease_is_not_part_of_the_comparison(authority):
    app, root, _, query = authority
    first = _evidence(app, root, root, query)
    _answer(app, first, first | {"leaseRemainingSeconds": 5})
    assert len(_content(app, root, root)["members"]) == 2


def test_seats_that_change_between_readings_refuse(authority, monkeypatch):
    app, root, acl, query = authority
    _answer(app, _evidence(app, root, root, query))
    publish, readings = roster_content.published_seats, []

    def removed_after_the_first(*args):
        readings.append(publish(*args))
        if len(readings) == 1:
            app._orgfs_runtime.facade.remove_member(acl, "user:bob")
        return readings[-1]

    monkeypatch.setattr(roster_content, "published_seats", removed_after_the_first)
    with pytest.raises(_AdmitFailure):
        _content(app, root, root)
    assert len(readings) == 2


@pytest.mark.parametrize("rows", [
    [_signing("node-b"), _signing("node-a") | {"publicKey": _signing("node-b")["publicKey"]}],
    [_signing("node-b"), _signing("node-b") | {"publicKey": key("second")}],
    [_signing("node-b"), _signing("node-z") | {"publicKey": _signing("node-b")["publicKey"]}],
    [{"deviceId": "node-b", "publicKey": key("signing-node-b")}],
], ids=["shared-key", "repeated-device", "shared-with-unseated", "malformed"])
def test_ambiguous_signing_keys_refuse_the_whole_content(authority, rows):
    app, root, _, query = authority
    _answer(app, _evidence(app, root, root, query, extra=("node-z",)) | {"signingKeys": rows})
    with pytest.raises(_AdmitFailure):
        _content(app, root, root)


def test_a_seat_without_an_active_network_member_refuses(authority):
    app, root, _, query = authority
    evidence = _evidence(app, root, root, query)
    evidence["members"][1]["state"] = "tombstone"
    _answer(app, evidence)
    with pytest.raises(_AdmitFailure):
        _content(app, root, root)


def test_a_sidecar_without_local_evidence_asks_for_an_upgrade(authority, monkeypatch):
    app, root, _, _ = authority
    client = fake_wire(monkeypatch, [])
    sent = []
    client._send = sent.append
    app._forwarding_supervisor = client
    with pytest.raises(ForwardingSidecarError) as refused:
        _content(app, root, root)
    assert refused.value.code == "PEER_UPGRADE_REQUIRED"
    assert sent == []
