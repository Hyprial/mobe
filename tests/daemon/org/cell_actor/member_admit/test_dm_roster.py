"""Current account and committed org seats are required for every DM roster."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from mobe.core.app.application.netendpoints.forwarding import _ForwardingOpsMixin
from mobe.core.app.application.netendpoints.org_admission import admit_org_member
from mobe.core.edge.services.forwarding import ForwardingSidecarError
from tests.daemon.forwarding.membership.budgets.test_timeouts import fake_wire
from tests.daemon.org.cell_actor.test_org_cell_actor import ALICE_OWNER, ALICE_UID, BOB_DEVICE_UID
from tests.support.tailnet_membership import FakeMembershipSidecar, key, member

from .test_member_admit_callback import BOB_UID, _close_app, _create_bound_org, _make_app, _row
from .test_same_account_second_device import _decision, _record_issuance


@pytest.mark.parametrize("op", ["dm-roster", "dm-seal", "dm-open"])
def test_dm_wire(monkeypatch, op):
    client = fake_wire(monkeypatch, [])
    assert client.membership_request(op, {"tailnetId": "root"}) == {"ok": True}


def _identity(node):
    return {k: node[k] for k in ("owner", "deviceId", "masterPublic", "serverPublic")}


@pytest.fixture
def authority(tmp_path: Path):
    app = _make_app(tmp_path, store_dir=tmp_path / "spaces")
    try:
        root, acl = _create_bound_org(app, "group-dm")
        local = member(ALICE_OWNER, app.node_id)
        remote = member("bob", "node-b")
        remote["clientPublicByServer"][local["serverPublic"]] = key("peer")
        query = {"authority": _identity(local), "tailnetRevision": 1, "grants": []}
        _grant(app, query, root, root, remote)
        yield app, root, acl, query
    finally:
        _close_app(app)


def _grant(app, query, root, space, node, *, existing_acl=None):
    invite = "i-" + node["deviceId"] + space
    generation = "g-" + node["deviceId"] + space
    subject = BOB_UID.removeprefix("u.")
    peer = node["clientPublicByServer"][query["authority"]["serverPublic"]]
    fields = dict(root=root, space_id=space, invite_id=invite, generation=generation, owner=node["owner"], peer=peer)
    _record_issuance(app, **fields, sub=subject, acl=existing_acl)
    if not existing_acl:
        from mobe.core.domain.cells.kinds.org.network.request.store import read_issuance_state, write_issuance_state
        saved = read_issuance_state(app.mobe_home, space, generation)
        saved["aclSpaceId"] = app._orgfs_runtime.facade.space_meta(space)["aclSpaceId"]
        write_issuance_state(app.mobe_home, saved)
    decision = _decision(**fields, device=node, bound_subject=subject)
    query["grants"].append({"decision": decision, "existingMember": existing_acl is not None})
    if not existing_acl:
        assert admit_org_member(
            app, tailnet_id=root, space_id=space, owner=node["owner"], bound_subject=subject,
            invite_id=invite, generation=generation, peer=peer, device_id=node["deviceId"],
        ) == ""


def _read(app, root, space, query, requester="node-b"):
    return _ForwardingOpsMixin._serve_dm_roster(app, root, space, requester, query)


def test_authority_current_binding_and_completed_seats(authority):
    app, root, acl, query = authority
    fs = app._orgfs_runtime.facade
    snapshots = [fs.read_space_members(space) for space in (root, acl)]
    reply = _read(app, root, root, query)
    assert reply == _read(app, root, root, query, app.node_id)
    assert len(reply["scopeRevision"]) == 64
    assert reply["seats"] == [
        {"deviceId": device, "uid": uid, "addedAt": _row(fs, root, principal).added_at,
         "aclAddedAt": _row(fs, acl, principal).added_at}
        for device, uid, principal in (
            (app.node_id, f"u.{ALICE_UID}", f"user:{ALICE_OWNER}"), ("node-b", BOB_UID, "user:bob"),
        )
    ]
    assert snapshots == [fs.read_space_members(space) for space in (root, acl)]
    assert _read(app, root, root, query, "not-joined") is None
    assert _read(app, "other", root, query) is None
    assert _read(app, root, acl, query) is None


@pytest.mark.parametrize("field", ["generation", "peer", "boundSubject", "owner", "state", "deviceId", "inviteId"])
def test_cannot_substitute_a_decision(authority, field):
    app, root, _, query = authority
    query["grants"][0]["decision"][field] = "different"
    assert _read(app, root, root, query) is None


@pytest.mark.parametrize("field", ["owner", "deviceId", "masterPublic", "serverPublic", "issuer", "home"])
def test_authority_cannot_assert_its_own_binding(authority, field):
    app, root, _, query = authority
    if field == "issuer":
        app.user_issuer = "https://other.example"
    elif field == "home":
        (app.mobe_home / "settings.json").write_text("{}")
    else:
        query["authority"][field] = "other"
    assert _read(app, root, root, query) is None


def test_child_proof_and_revocation(authority):
    app, root, _, query = authority
    child, child_acl = _create_bound_org(app, "group-child", parent="group-dm", parent_space_id=root, tailnet_id=root)
    assert _read(app, root, child, query) is None
    assert len(_read(app, root, child, query, app.node_id)["seats"]) == 1
    remote = member("bob", "node-b")
    remote["clientPublicByServer"][query["authority"]["serverPublic"]] = key("peer")
    _grant(app, query, root, child, remote)
    assert len(_read(app, root, child, query)["seats"]) == 2
    withdrawn = deepcopy(query)
    withdrawn["grants"].pop(0)
    assert _read(app, root, child, withdrawn) is None
    fs = app._orgfs_runtime.facade
    fs.remove_member(child_acl, "user:bob")
    assert _read(app, root, child, query) is None
    assert _read(app, root, root, query) is not None


def test_private_callback_is_correlated_and_cannot_serve_a_descriptor(monkeypatch, authority):
    app, root, _, query = authority
    client = fake_wire(monkeypatch, [])
    client.set_dm_roster_source(lambda *args: _ForwardingOpsMixin._serve_dm_roster(app, *args))
    sent = []
    client._send = sent.append
    retired = {"v": 8, "event": "org-admission-read", "requestId": "dm-4", "data": {
        "tailnetId": root, "spaceId": root, "requester": BOB_UID,
    }}
    assert client._reply_to_admission_read(json.dumps(retired).encode())
    assert not client._reply_to_admission_read(json.dumps(retired | {"v": 7}).encode())
    assert not client._reply_to_admission_read(json.dumps({"v": 8, "event": "state", "note": retired["event"]}).encode())
    assert sent == []
    event = {"v": 8, "event": "dm-roster-read", "requestId": "dm-4", "data": {
        "tailnetId": root, "spaceId": root, "requesterDeviceId": "node-b", "query": query,
    }}
    assert client._reply_to_admission_read(json.dumps(event).encode())
    assert sent == [{"v": 8, "op": "dm-roster-description", "requestId": "dm-4",
                     "description": _read(app, root, root, query)}]
    event["data"]["query"]["grants"][0]["decision"]["state"] = "withdrawn"
    assert client._reply_to_admission_read(json.dumps(event).encode())
    assert sent[-1]["description"] is None


def test_existing_seat_must_still_be_proven(authority):
    app, root, acl, query = authority
    second = member("bob", "node-c")
    second["clientPublicByServer"][query["authority"]["serverPublic"]] = key("peer-2")
    _grant(app, query, root, root, second, existing_acl=acl)
    reply = _read(app, root, root, query, "node-c")
    assert [r["uid"] for r in reply["seats"]].count(BOB_UID) == 2
    assert reply["seats"][1]["addedAt"] == reply["seats"][2]["addedAt"]
    query["grants"].pop(0)
    assert _read(app, root, root, query, "node-c") is None


def test_same_name_rejoin_does_not_restore_removed_device(authority):
    app, root, acl, query = authority
    fs = app._orgfs_runtime.facade
    old = _read(app, root, root, query)
    for space, mode in ((root, "rw"), (acl, "ro")):
        fs.remove_member(space, "user:bob")
        fs.invite(space, "user:bob", mode)
    assert _read(app, root, root, query) is None
    updated = _read(app, root, root, query, app.node_id)
    assert updated["scopeRevision"] != old["scopeRevision"]
    assert len(updated["seats"]) == 1


@pytest.mark.parametrize("state", ["pending", "withdrawn", "missing"])
def test_requires_a_completed_v2_record(authority, state):
    app, root, _, query = authority
    record, = (app.mobe_home / "state/org/member-admit/invites").glob("*.json")
    if state == "missing":
        record.unlink()
    else:
        record.write_text(json.dumps({**json.loads(record.read_text()), "state": state}))
    assert _read(app, root, root, query) is None


def _wire_read(app, root, query, callback):
    from mobe.core.edge.services.tailnet.maintenance.settings import pin_authority

    local = member(ALICE_OWNER, app.node_id)
    remote = member("bob", "node-b")
    remote["clientPublicByServer"][local["serverPublic"]] = key("peer")
    supervisor = FakeMembershipSidecar(owner=ALICE_OWNER, device_id=app.node_id)
    supervisor.seed(root, members=[local, remote])
    pin_authority(callback.mobe_home, root, supervisor.tailnets[root]["authority"])
    status = supervisor.membership_request("membership-status", {"tailnetId": root})
    table, = status["tailnets"]
    table["closed"] = False
    by_device = {n["deviceId"]: _identity(n) for n in (local, remote)}
    proof = _read(app, root, root, query)
    result = {
        "tailnetId": root, "spaceId": root, "authorityDeviceId": app.node_id, "tailnetRevision": 1,
        "revision": "a" * 64, "scopeRevision": proof["scopeRevision"],
        "members": [
            {**by_device[row["deviceId"]], **row, "revision": "a" * 64, "state": "active"}
            for row in proof["seats"]
        ],
    }
    calls = []

    def request(op, params, *, deadline):
        calls.append(op)
        if op == "membership-status":
            assert params == {"tailnetId": root}
            return deepcopy(status)
        assert op == "dm-roster" and params == {"tailnetId": root, "spaceId": root}
        return deepcopy(result)

    callback._tailnet_service._rpc.request = request
    return table, result, calls


def test_self_and_member_use_the_same_live_validation(authority, tmp_path):
    from tests.daemon.org.cell_actor.test_org_cell_actor import _OrgApp
    from mobe.core.app.composition.cells import close_cell_runtime

    app, root, _, query = authority
    peer = _OrgApp(
        tmp_path, owner="bob", user_id=BOB_UID.removeprefix("u."), node_id="node-b",
        device_uid=BOB_DEVICE_UID, runtime=app._orgfs_runtime,
    )
    peer._orgfs_runtime = app._orgfs_runtime
    try:
        _, expected, _ = _wire_read(app, root, query, app)
        table, _, calls = _wire_read(app, root, query, peer)
        table.update(role="member", leaseRemainingSeconds=290)
        assert _ForwardingOpsMixin._dm_roster(app, root, root) == expected
        assert _ForwardingOpsMixin._dm_roster(peer, root, root) == expected
        table["members"][1]["state"] = "tombstone"
        with pytest.raises(ForwardingSidecarError):
            _ForwardingOpsMixin._dm_roster(peer, root, root)
        assert calls == ["dm-roster", "membership-status"] * 2
    finally:
        close_cell_runtime(peer)
        peer._actor_hosts.shutdown()


@pytest.mark.parametrize("field,value", [
    ("tailnetRevision", 2), ("tailnetRevision", True), ("authorityDeviceId", "node-b"),
    ("revision", "old"), ("spaceId", "sibling"), ("scopeRevision", ""),
    ("memberReady", False), ("closed", True), ("addedAt", "mismatch"), ("aclAddedAt", "mismatch"),
    ("masterPublic", key("another")), ("serverPublic", key("another")), ("uid", "bob"),
    ("state", "tombstone"), ("owner", ALICE_OWNER), ("receiver", "node-c"),
])
def test_failed_member_evidence_refuses_read(authority, field, value):
    app, root, _, query = authority
    table, reply, _ = _wire_read(app, root, query, app)
    if field in reply:
        reply[field] = value
    elif field in table:
        table[field] = value
    else:
        reply["members"][1][field] = value
    with pytest.raises(ForwardingSidecarError):
        _ForwardingOpsMixin._dm_roster(app, root, root)


@pytest.mark.parametrize("op", ["dm-seal", "dm-open"])
def test_dm_crypto_passthrough_stays_on_tailnet_service(tmp_path, op):
    from mobe.core.edge.services.tailnet import TailnetService

    calls = []

    def request(name, params, *, timeout):
        calls.append((name, params, timeout))
        return {"data": "opaque"}

    service = TailnetService(home=tmp_path, rpc=request)
    method = service.dm_seal if op == "dm-seal" else service.dm_open
    assert method({"binding": "opaque"}, deadline=1.0) == {"data": "opaque"}
    assert calls == [(op, {"binding": "opaque"}, 1.0)]


@pytest.mark.parametrize("mutation", ["error", "version", "duplicate", "expired", "pin"])
def test_stale_or_ambiguous_local_roster_cannot_authorize(authority, mutation):
    app, root, _, query = authority
    table, result, _ = _wire_read(app, root, query, app)
    if mutation == "error":
        table["code"] = "AUTHORITY_UNREACHABLE"
    elif mutation == "version":
        table["members"][1].pop("revision")
    elif mutation == "duplicate":
        result["members"].append(result["members"][1])
    elif mutation == "expired":
        table.update(role="member", memberReady=False, leaseRemainingSeconds=0)
    else:
        app._tailnet_service.authority_pin = lambda _: "changed"
    with pytest.raises(ForwardingSidecarError):
        _ForwardingOpsMixin._dm_roster(app, root, root)


def _signing_read(app, root, query, *, rows=None, code=None):
    """Answer keyed reads like the sidecar does, on top of the plain live roster."""
    _, plain, calls = _wire_read(app, root, query, app)
    request = app._tailnet_service._rpc.request
    default = [
        {"deviceId": row["deviceId"], "deviceUid": digit * 32, "publicKey": digit * 43 + "="}
        for digit, row in zip("ab", plain["members"], strict=True)
    ]
    rows = default if rows is None else rows(default)

    def keyed(op, params, *, deadline):
        if "signingKeys" not in params:
            return request(op, params, deadline=deadline)
        calls.append(op + "+keys")
        assert params == {"tailnetId": root, "spaceId": root, "signingKeys": True}
        if code is not None:
            raise ForwardingSidecarError("refused", code=code)
        return {**deepcopy(plain), "signingRevision": "b" * 64, "signingKeys": deepcopy(rows)}

    app._tailnet_service._rpc.request = keyed
    return plain, rows, calls


def test_signing_keys_are_joined_with_verified_seats(authority):
    app, root, _, query = authority
    plain, rows, calls = _signing_read(app, root, query)
    uids = {row["deviceId"]: row["uid"] for row in plain["members"]}
    reply = _ForwardingOpsMixin._dm_roster(app, root, root, signing_keys=True)
    assert reply == {**plain, "signingRevision": "b" * 64,
                     "signingKeys": [{"uid": uids[row["deviceId"]], **row} for row in rows]}
    assert calls == ["dm-roster+keys", "membership-status"]
    assert _ForwardingOpsMixin._dm_roster(app, root, root) == plain


@pytest.mark.parametrize("rows", [
    lambda rows: [{**rows[0], "deviceId": "stranger"}, rows[1]],
    lambda rows: [rows[0], {**rows[1], "deviceId": rows[0]["deviceId"]}],
    lambda rows: [rows[0], {**rows[1], "deviceUid": rows[0]["deviceUid"]}],
    lambda rows: [rows[0], {**rows[1], "publicKey": rows[0]["publicKey"]}],
    lambda rows: [{**rows[0], "uid": "u.claimed"}, rows[1]],
    lambda rows: [{**rows[0], "publicKey": None}, rows[1]],
    lambda rows: None,
])
def test_an_ambiguous_key_voids_the_read_like_any_failed_roster(authority, rows):
    app, root, _, query = authority
    _signing_read(app, root, query, rows=rows)
    with pytest.raises(ForwardingSidecarError) as refused:
        _ForwardingOpsMixin._dm_roster(app, root, root, signing_keys=True)
    assert refused.value.code == "MEMBER_CONFLICT"


def test_an_older_sidecar_or_authority_means_no_keys(authority):
    app, root, _, query = authority
    plain, _, calls = _signing_read(app, root, query, code="PEER_UPGRADE_REQUIRED")
    empty = {**plain, "signingRevision": None, "signingKeys": []}
    assert _ForwardingOpsMixin._dm_roster(app, root, root, signing_keys=True) == empty
    assert calls == ["dm-roster+keys", "dm-roster", "membership-status"]


def test_other_refusals_of_a_keyed_read_stay_errors(authority):
    app, root, _, query = authority
    _signing_read(app, root, query, code="AUTHORITY_UNREACHABLE")
    with pytest.raises(ForwardingSidecarError) as refused:
        _ForwardingOpsMixin._dm_roster(app, root, root, signing_keys=True)
    assert refused.value.code == "AUTHORITY_UNREACHABLE"


def test_a_missing_own_key_is_logged(authority):
    from mobe.core.app.application.netendpoints.reconciliation.signing_keys import handover_for

    app, root, _, query = authority
    _, rows, _ = _signing_read(app, root, query)
    events = []
    app._log = lambda level, component, event, **fields: events.append(event)
    own = next(row for row in rows if row["deviceId"] == app.node_id)
    handover_for(app).handed = (own["deviceUid"], own["publicKey"])
    _ForwardingOpsMixin._dm_roster(app, root, root, signing_keys=True)
    assert events == []
    handover_for(app).handed = (own["deviceUid"], "another key")
    _ForwardingOpsMixin._dm_roster(app, root, root, signing_keys=True)
    assert events == ["group.signing_key_missing"]
