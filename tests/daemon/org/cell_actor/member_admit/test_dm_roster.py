"""Current account and committed org seats are required for every DM roster."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from mobe.core.app.application.netendpoints.forwarding import _ForwardingOpsMixin
from mobe.core.app.application.netendpoints.org_admission import admit_org_member
from mobe.core.app.application.netendpoints.reconciliation import dm_roster, reconcile_invitations
from mobe.core.domain.cells.kinds.org.interface import read_issuance_state
from mobe.core.domain.cells.kinds.org.network.ipc import ipc_org_remove
from mobe.core.domain.cells.kinds.org.network.request.store import write_issuance_state
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.services.forwarding import ForwardingSidecarError
from mobe.kernel import DaemonRequestError
from tests.daemon.forwarding.membership.budgets.test_timeouts import fake_wire
from tests.daemon.org.cell_actor.test_org_cell_actor import ALICE_OWNER, ALICE_UID, BOB_DEVICE_UID
from tests.support.tailnet_membership import FakeMembershipSidecar, key, member

from .test_member_admit_callback import BOB_UID, _close_app, _create_bound_org, _make_app, _row
from .test_same_account_second_device import _decision, _record_issuance, _wire_sidecar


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


def _second_device(app, query, root, space, acl, device="node-c"):
    second = member("bob", device)
    second["clientPublicByServer"][query["authority"]["serverPublic"]] = key("peer-2")
    _grant(app, query, root, space, second, existing_acl=acl)


def _remove_device(query, device):
    query["grants"][:] = [grant for grant in query["grants"] if grant["decision"]["deviceId"] != device]


@pytest.mark.parametrize("removed,kept", [("node-b", "node-c"), ("node-c", "node-b")], ids=["first", "later"])
def test_other_device_of_the_account_stays_when_one_is_removed(authority, removed, kept):
    app, root, acl, query = authority
    _second_device(app, query, root, root, acl)
    before = _read(app, root, root, query, kept)
    assert [row["uid"] for row in before["seats"]].count(BOB_UID) == 2
    assert before["seats"][1]["addedAt"] == before["seats"][2]["addedAt"]
    _remove_device(query, removed)
    reply = _read(app, root, root, query, kept)
    assert reply is not None
    assert reply["seats"] == [row for row in before["seats"] if row["deviceId"] != removed]
    assert _read(app, root, root, query, removed) is None


def _live(app, root, query):
    """The grants the sidecar lists: those of active devices only."""
    members = app._forwarding_supervisor.tailnets[root]["members"]
    active = [g for g in query["grants"] if members[g["decision"]["deviceId"]]["state"] == "active"]
    return {**query, "grants": active}


@pytest.fixture
def two_devices(authority):
    app, root, acl, query = authority
    _second_device(app, query, root, root, acl)
    sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id=app.node_id)
    devices = [member("bob", "node-b"), member("bob", "node-c")]
    for device, grant in zip(devices, query["grants"], strict=True):
        device["clientPublicByServer"][sidecar.local["serverPublic"]] = grant["decision"]["peer"]
    sidecar.seed(root, members=[sidecar.local, *devices])
    withdrawn = []
    _wire_sidecar(app, sidecar, [grant["decision"] for grant in query["grants"]], withdrawn)
    app.network_isolated = False
    return app, root, query, withdrawn


@pytest.mark.parametrize("removed,kept", [("node-b", "node-c"), ("node-c", "node-b")], ids=["first", "later"])
def test_removing_one_device_keeps_the_admission_that_proves_the_other(two_devices, removed, kept):
    app, root, query, withdrawn = two_devices
    record, = (app.mobe_home / "state/org/member-admit/invites").glob("*.json")
    admitted = record.read_text()
    args = {"org": "group-dm", "user": "bob"}
    preview = ipc_org_remove(app, {**args, "deviceIds": [removed]})
    done = ipc_org_remove(app, {**args, "confirmed": True, "operationId": preview["operationId"],
                                "deviceIds": preview["deviceIds"]})
    assert (done["phase"], done["deviceIds"], done["remainingDeviceIds"]) == ("complete", [removed], [kept])
    reconcile_invitations(app)
    assert record.read_text() == admitted
    assert json.loads(admitted)["state"] == "completed"
    assert withdrawn == []
    live = _live(app, root, query)
    assert [row["deviceId"] for row in _read(app, root, root, live, kept)["seats"]] == [app.node_id, kept]
    assert _read(app, root, root, live, removed) is None


@pytest.mark.parametrize("retry", [False, True], ids=["reconcile", "retry"])
def test_interrupted_removal_of_a_verified_member_clears_the_seat(two_devices, monkeypatch, retry):
    app, root, query, _ = two_devices
    fs = app._orgfs_runtime.facade
    acl = fs.space_meta(root)["aclSpaceId"]
    principal = "user:bob"

    def seat_rows():
        return tuple(_row(fs, space, principal) for space in (root, acl))

    before = seat_rows()
    assert all(row is not None and row.removed_at is None for row in before)
    args = {"org": "group-dm", "user": principal}
    preview = ipc_org_remove(app, {**args, "deviceIds": ["node-b"]})
    first = ipc_org_remove(app, {
        **args, "confirmed": True, "operationId": preview["operationId"], "deviceIds": preview["deviceIds"],
    })
    assert (first["phase"], first["deviceIds"], first["remainingDeviceIds"]) == ("complete", ["node-b"], ["node-c"])
    reconcile_invitations(app)
    assert seat_rows() == before

    preview = ipc_org_remove(app, args)
    confirm = {
        **args, "confirmed": True, "operationId": preview["operationId"], "deviceIds": preview["deviceIds"],
    }

    def fail_directory_write(space_id, user):
        assert (space_id, user) == (root, principal)
        raise OrgFsError("storage-unavailable", {"message": "injected directory write failure"})

    with monkeypatch.context() as patch:
        patch.setattr(fs, "remove_member", fail_directory_write)
        with pytest.raises(DaemonRequestError) as error:
            ipc_org_remove(app, confirm)
    assert error.value.code == "storage-unavailable"
    later = query["grants"][1]["decision"]
    assert later["state"] == "withdrawn"
    grant = read_issuance_state(app.mobe_home, root, later["generation"])
    assert grant is not None
    assert grant["seatWithdrawal"] == "complete"
    assert grant["withdrawalRemovalId"] == preview["operationId"]
    assert seat_rows() == before
    record, = (app.mobe_home / "state/org/member-admit/invites").glob("*.json")
    redemption = json.loads(record.read_text())
    assert redemption["state"] == "completed"
    assert redemption["boundSubject"] == BOB_UID.removeprefix("u.")

    if retry:
        assert ipc_org_remove(app, confirm)["phase"] == "complete"
    else:
        del app._invitation_cursors
        reconcile_invitations(app)

    assert all(row is not None and row.removed_at is not None for row in seat_rows())


def test_removing_the_account_refuses_its_later_device_from_the_first_step(two_devices):
    app, root, query, _ = two_devices
    _remove_device(query, "node-b")
    assert _read(app, root, root, query, "node-c") is not None
    request, during = app._tailnet_service._rpc.request, []

    def watched(op, params, *, deadline):
        if op == "invite-withdraw":
            during.append(_read(app, root, root, query, "node-c"))
        return request(op, params, deadline=deadline)

    app._tailnet_service._rpc.request = watched
    args = {"org": "group-dm", "user": "bob"}
    preview = ipc_org_remove(app, args)
    done = ipc_org_remove(app, {**args, "confirmed": True, "operationId": preview["operationId"],
                                "deviceIds": preview["deviceIds"]})
    assert done["phase"] == "complete"
    assert during == [None]
    reconcile_invitations(app)
    assert _read(app, root, root, query, "node-c") is None


def test_each_seat_is_searched_once_for_one_request(authority, monkeypatch):
    app, root, acl, query = authority
    for device in ("node-c", "node-d"):
        _second_device(app, query, root, root, acl, device)
    _remove_device(query, "node-b")
    search, searched = dm_roster.pinned_seat_subject, []

    def counted(home, version, owner, **options):
        searched.append(version["principal"])
        return search(home, version, owner, **options)

    monkeypatch.setattr(dm_roster, "pinned_seat_subject", counted)
    assert len(_read(app, root, root, query, "node-c")["seats"]) == 3
    assert searched == ["user:bob"]
    assert len(_read(app, root, root, query, "node-d")["seats"]) == 3
    assert searched == ["user:bob"] * 2


def test_a_withdrawal_between_the_two_readings_of_a_request_refuses_the_device(two_devices, monkeypatch):
    app, root, query, _ = two_devices
    first = query["grants"][0]["decision"]
    _remove_device(query, "node-b")
    assert _read(app, root, root, query, "node-c") is not None
    record, = (app.mobe_home / "state/org/member-admit/invites").glob("*.json")
    publication, readings = dm_roster._publication, []

    def withdrawn_after_the_first(*args):
        readings.append(publication(*args))
        if len(readings) == 1:
            first["state"] = "withdrawn"
            reconcile_invitations(app)
            assert json.loads(record.read_text())["state"] == "withdrawn"
        return readings[-1]

    monkeypatch.setattr(dm_roster, "_publication", withdrawn_after_the_first)
    assert _read(app, root, root, query, "node-c") is None
    assert readings[0] is not None


@pytest.mark.parametrize("target", ["unrelated", "own"])
def test_an_unreadable_admission_affects_only_the_device_it_proves(authority, monkeypatch, target):
    app, root, acl, query = authority
    _second_device(app, query, root, root, acl)
    events = []
    monkeypatch.setattr(app, "_log", lambda level, area, event, **fields: events.append((level, event, fields)))
    record, = (app.mobe_home / "state/org/member-admit/invites").glob("*.json")
    if target == "unrelated":
        _remove_device(query, "node-b")
        record = record.with_name("another.json")
    record.write_text("{")
    replies = [_read(app, root, root, query, node) for node in ("node-c", app.node_id, "node-c")]
    if target == "unrelated":
        assert [row["deviceId"] for row in replies[0]["seats"]] == [app.node_id, "node-c"]
    else:
        assert replies[0] is None
        assert [row["deviceId"] for row in replies[1]["seats"]] == [app.node_id]
    noted = [row for row in events if row[1] == "org.roster.admission-unreadable"]
    assert [(level, set(fields), fields["record"]) for level, _, fields in noted] == [
        ("warn", {"record", "errorType"}, record.stem)
    ]
    assert "bob" not in json.dumps(noted)


@pytest.mark.parametrize("change", [
    "missing", "unreadable", "damaged-second", "pending", "withdrawn", "subject", "left", "rejoined",
    "first-seat-withdrawal", "own-seat-withdrawal",
])
def test_later_device_needs_the_proof_of_its_current_seat(authority, change):
    app, root, acl, query = authority
    _second_device(app, query, root, root, acl)
    _remove_device(query, "node-b")
    fs = app._orgfs_runtime.facade
    record, = (app.mobe_home / "state/org/member-admit/invites").glob("*.json")
    if change == "missing":
        record.unlink()
    elif change == "unreadable":
        record.write_text("{")
    elif change == "damaged-second":
        record.with_name("another.json").write_text(record.read_text())
    elif change in ("pending", "withdrawn"):
        record.write_text(json.dumps({**json.loads(record.read_text()), "state": change}))
    elif change == "subject":
        record.write_text(json.dumps({**json.loads(record.read_text()), "boundSubject": "another"}))
    elif change.endswith("seat-withdrawal"):
        device = "node-b" if change.startswith("first") else "node-c"
        saved = read_issuance_state(app.mobe_home, root, f"g-{device}{root}")
        write_issuance_state(app.mobe_home, {**saved, "seatWithdrawal": "pending"})
    else:
        for space, mode in ((root, "rw"), (acl, "ro")):
            fs.remove_member(space, "user:bob")
            if change == "rejoined":
                fs.invite(space, "user:bob", mode)
    assert _read(app, root, root, query, "node-c") is None
    assert [row["deviceId"] for row in _read(app, root, root, query, app.node_id)["seats"]] == [app.node_id]


def test_later_device_of_a_child_organization_stays_when_the_first_is_removed(authority):
    app, root, acl, query = authority
    child, child_acl = _create_bound_org(app, "group-child", parent="group-dm", parent_space_id=root, tailnet_id=root)
    first = member("bob", "node-b")
    first["clientPublicByServer"][query["authority"]["serverPublic"]] = key("peer")
    _grant(app, query, root, child, first)
    _second_device(app, query, root, root, acl)
    _second_device(app, query, root, child, child_acl)
    assert len(_read(app, root, child, query, "node-c")["seats"]) == 3
    _remove_device(query, "node-b")
    reply = _read(app, root, child, query, "node-c")
    assert reply is not None
    assert {row["deviceId"] for row in reply["seats"]} == {app.node_id, "node-c"}
    app._orgfs_runtime.facade.remove_member(child_acl, "user:bob")
    assert _read(app, root, child, query, "node-c") is None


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
def test_dm_crypto_passthrough_uses_device_keys(tmp_path, op):
    from types import SimpleNamespace
    from mobe.core.app.composition.tailnet import build_tailnet_service

    calls = []

    def request(name, params, *, timeout):
        calls.append((name, params, timeout))
        return {"data": "opaque"}

    app = SimpleNamespace(mobe_home=tmp_path, _forwarding_supervisor=SimpleNamespace(membership_request=request))
    app._tailnet_service = build_tailnet_service(app)
    service = app._device_keys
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
