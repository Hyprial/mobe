"""Real organization lifecycle and OrgFS replication through an in-memory device network."""

from contextlib import ExitStack
from datetime import datetime
from inspect import getsourcefile

import mobe
import pytest

from mobe.core.app.application.netendpoints.org_admission import redemption_key
from mobe.core.app.application.netendpoints.reconciliation import reconcile_invitations
from mobe.core.app.application.netendpoints import forwarding
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.domain.cells.kinds.org.org_directory.invite import decode_invite
from mobe.core.edge.adapters.transport.transport.native import selection
from mobe.core.edge.services.forwarding import ForwardingSidecarController, ForwardingSidecarSupervisor
from mobe.core.edge.services.forwarding import membership, slots
from mobe.core.edge.services.forwarding.authority import ForwardingControllerAuthority
from mobe.core.edge.services.forwarding.membership.impl import network
from mobe.core.edge.services.forwarding.slots import reconcile
from mobe.core.edge.services.tailnet import DeviceKeyReader, DeviceKeys, TailnetService
from mobe.core.edge.services.tailnet.sidecar.rpc import SidecarRpc
from mobe.core.runtime.ports import AllLocal, AuthoritySeed, Binding, InviteGrant, Op, RedeemInvite, Scope
from tests.daemon.orgfs.runtime_state.support import eventually
from tests.support.org_keys import org_key, service as org_services
from tests.support.tailnet_membership import confirmation

from . import mesh_support
from .mesh_support import MemoryMesh, assemble


def _guard_network(monkeypatch):
    hits = []

    def block(component, name):
        label = f"{component.__name__}.{name}"

        def reject(*args, **kwargs):
            hits.append(label)
            pytest.fail(f"production network used: {label}")

        monkeypatch.setattr(component, name, reject)
        print(f"blocked={label}")

    for adapter in (selection.PythonTransport, selection.RustTransport, TailnetService, DeviceKeyReader, DeviceKeys, SidecarRpc,
                    ForwardingControllerAuthority, ForwardingSidecarController, ForwardingSidecarSupervisor, slots.SlotAssignments):
        for name in dir(adapter):
            if name == "__init__" or (not name.startswith("__") and callable(getattr(adapter, name))):
                block(adapter, name)
    for component in (membership, membership.impl, network, forwarding, org_services):
        block(component, "attach")
    block(org_services.OrgNetworkApp, "_attach_org_peers")
    for name in ("_attach_org_peers", "_start_forwarding_supervisor", "_redial_forwarding", "_rebind_forwarding_endpoint"):
        block(forwarding._ForwardingOpsMixin, name)
    block(forwarding, "reconcile_slot_bindings")
    block(forwarding, "slot_store_for_app")
    for component in (slots, reconcile):
        for name in ("bind_peer_slot", "unbind_peer_slot", "reconcile_slot_bindings", "slot_store_for_app"):
            block(component, name)
    return hits


@pytest.mark.parametrize("component, name", [
    (forwarding._ForwardingOpsMixin, "_attach_org_peers"),
    (org_services.OrgNetworkApp, "_attach_org_peers"),
    (org_services, "attach"),
])
def test_production_attach_is_rejected(tmp_path, monkeypatch, component, name):
    assert getattr(component, name) is network.attach
    hits = _guard_network(monkeypatch)
    monkeypatch.setattr(mesh_support, "attach", getattr(component, name))
    with pytest.raises(pytest.fail.Exception, match="production network used"):
        _flow(tmp_path)
    assert hits == [f"{component.__name__}.{name}"]


def test_production_slot_store_is_rejected(tmp_path, monkeypatch):
    hits = _guard_network(monkeypatch)
    with pytest.raises(pytest.fail.Exception, match="production network used"):
        slots.SlotAssignments(tmp_path)
    assert hits == ["SlotAssignments.__init__"]


def _mode(fs, space, user):
    return {entry.user: entry.mode for entry in fs.members(space)}.get(user)


def test_mesh_standin_org_flow(tmp_path, monkeypatch, request):
    print(f"collected={len(request.session.items)} mobe={mobe.__file__}")
    print(f"reconcile_invitations={getsourcefile(reconcile_invitations)}")
    hits = _guard_network(monkeypatch)
    _flow(tmp_path)
    assert hits == []


def _nodes(stack, tmp_path, mesh):
    owner = assemble(stack, tmp_path, mesh, "alice")
    member = assemble(stack, tmp_path, mesh, "bob", redial=lambda: reconcile_invitations(owner[0]))
    return owner, member


def test_admin_removal_uses_confirmed_devices(tmp_path, monkeypatch):
    hits = _guard_network(monkeypatch)
    mesh = MemoryMesh()
    org = org_key("standin-removal")
    with ExitStack() as stack:
        (app, authority, owner, _), (_, member, joiner, _) = _nodes(stack, tmp_path, mesh)
        created = owner.create(org)
        root, acl = created["spaceId"], created["aclSpaceId"]
        link = owner.invite(org)["link"]
        member.expected_join_token = decode_invite(link).token
        joiner.execute(link)
        preview = owner.remove(org, "user:bob")
        assert preview["phase"] == "pending-confirmation" and preview["deviceIds"] == ["node-bob"]
        assert member.connected() and not any(c[0] == "revoke_devices" for c in authority.calls)
        done = owner.remove(org, "user:bob", confirmed=True, **confirmation(preview))
        assert done["phase"] == "complete" and done["operationId"] == preview["operationId"]
        revoke, = [call for call in authority.calls if call[0] == "revoke_devices"]
        assert revoke[1] == Binding(root, root, root, True) and revoke[3] == Op(preview["operationId"], 2.0)
        assert revoke[2].device_ids == ("node-bob",) and revoke[2].expected_revision == 2
        assert revoke[2].confirmed and revoke[2].reason == "operator-removal"
        assert all(_mode(app._orgfs_runtime.facade, space, "user:bob") is None for space in (root, acl))
        assert mesh.streams[root].closed and not member.connected()
        with pytest.raises(PermissionError):
            member.connect("node-alice", "memory://alice")
    assert hits == []


def _flow(tmp_path):
    mesh = MemoryMesh()
    mesh.print_sources()
    root_org, child_org = org_key("standin-root"), org_key("standin-child")
    with ExitStack() as stack:
        (owner_app, authority, owner, send), (user_app, member, joiner, receive) = _nodes(stack, tmp_path, mesh)
        owner_fs, member_fs = owner_app._orgfs_runtime.facade, user_app._orgfs_runtime.facade
        assert not member_fs.spaces()
        records = []
        for org, parent in ((root_org, None), (child_org, root_org)):
            created = owner.create(org, parent=parent)
            directory, acl = created["spaceId"], created["aclSpaceId"]
            root = records[0][0] if parent else directory
            target = Binding(directory, root, root, parent is None)
            assert ("create", target, AuthoritySeed(), Op(f"create-{directory}", 2.0)) in authority.calls
            assert ("bind", Scope(directory, root, False, root) if parent else Scope(directory)) in authority.calls
            link = owner.invite(org)["link"]
            parsed = decode_invite(link)
            assert parsed.tailnet is not None
            invite_id = parsed.tailnet["inviteId"]
            assert (parsed.inviter_address, parsed.tailnet["authority"]["address"]) == ("memory://alice", "memory://alice")
            expiry = int(datetime.fromisoformat(parsed.expires_at).timestamp() * 1000)
            issue_op = Op(mesh.decisions[invite_id]["generation"], 2.0)
            assert authority.calls[-1] == ("invite", target, InviteGrant(directory, expiry), issue_op)
            assert not _mode(owner_fs, directory, "user:bob") and not _mode(owner_fs, acl, "user:bob")
            first_call = len(member.calls)
            member.expected_join_token = parsed.token
            joined = joiner.execute(link)
            binding = ("bind", Scope(directory, root, False) if parent else Scope(root))
            assert member.calls[first_call:] == [
                binding,
                ("join", target, RedeemInvite(parsed.tailnet), Op(f"redeem-{invite_id}", 2.0)),
                ("announce", member.receipt, "memory://bob", 2.0),
            ] + [binding, ("candidates", root, 2.0), ("connect", "node-alice", "memory://alice")] * 2
            assert [step["kind"] for step in joined["steps"]] == ["connect-inviter", "join-org", "register-device", "connect-members"]
            assert joined["steps"][2]["detail"] == "registered this device in the org directory"
            for fs in (owner_fs, member_fs):
                assert (_mode(fs, directory, "user:bob"), _mode(fs, acl, "user:bob")) == ("rw", "ro")
            with pytest.raises(OrgNetworkError) as reused:
                joiner.execute(link)
            assert reused.value.code == "INVITE_CONSUMED"
            records.append((directory, acl, invite_id))
        assert [call for call in member.calls if call[0] == "connect"] == [("connect", "node-alice", "memory://alice")] * 4

        root, root_acl, root_invite = records[0]
        child, child_acl, child_invite = records[1]
        old_stream = mesh.streams[root]
        packets = []
        packet_key = "mesh-standin/probe"
        stack.callback(receive.subscribe(packet_key, lambda packet: packets.append(packet.payload)).close)
        replies = []
        stack.callback(send.subscribe(packet_key + "-reply", lambda packet: replies.append(packet.payload)).close)
        for index, (writer, reader) in enumerate(((owner_app, user_app), (user_app, owner_app))):
            text = f"standin-{index}"
            writer._orgfs_runtime.facade.write_text(root, f"{text}.md", text)
            assert eventually(lambda: reader._orgfs_runtime.await_text(root, f"{text}.md", timeout=1))[0] == text

        for space, acl, invite_id in ((child, child_acl, child_invite), (root, root_acl, root_invite)):
            generation = mesh.decisions[invite_id]["generation"]
            owner_fs.remove_member(space, "user:bob")
            reconcile_invitations(owner_app)
            assert authority.calls[-1] == ("withdraw", root, invite_id, generation)
            receipt = mesh.decisions[invite_id]
            assert (receipt["state"], receipt["tailnetId"], receipt["spaceId"], receipt["inviteId"],
                    receipt["generation"], receipt["deviceId"]) == (
                        "withdrawn", root, space, invite_id, generation, member.local.device_id)
            assert not old_stream.closed
            start = len(authority.calls)
            reconcile_invitations(owner_app)
            assert authority.calls[start:start + 4] == [
                ("status", AllLocal(), 1.0), ("decisions", root, ""), ("bind", Scope(root)),
                ("status", Binding(root, root, root, True), 1.0),
            ]
            assert (_mode(owner_fs, space, "user:bob"), _mode(owner_fs, acl, "user:bob")) == (None, None)
            if space == child:
                assert not any(call[0] == "revoke" for call in authority.calls)
                assert (_mode(owner_fs, root, "user:bob"), _mode(owner_fs, root_acl, "user:bob")) == ("rw", "ro")
                send.put(packet_key, b"root survives child withdrawal")
                receive.put(packet_key + "-reply", b"reply")
                assert packets == [b"root survives child withdrawal"] and replies == [b"reply"]
        revokes = [call for call in authority.calls if call[0] == "revoke"]
        key = redemption_key(mesh.decisions[root_invite]["generation"], root_invite)
        assert revokes == [("revoke", root, "node-bob", 2, Op(f"withdraw-{key}-2", 1.0))]
        send.put(packet_key, b"revoked stream must not deliver")
        receive.put(packet_key + "-reply", b"revoked reply")
        assert packets == [b"root survives child withdrawal"] and replies == [b"reply"]
        assert old_stream.closed
        with pytest.raises(PermissionError):
            member.connect("node-alice", "memory://alice")
