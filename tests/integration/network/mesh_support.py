"""In-memory implementation of the old device network port for the org flow."""

from base64 import urlsafe_b64encode
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from inspect import getsourcefile
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.app.composition.cells import cell_runtime, close_cell_runtime
from mobe.core.domain.cells.kinds.org.cell_actor.sync import ensure_owner_org_cell
from mobe.core.domain.cells.kinds.org.network.directory import InvalidDeviceDiagnostics
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkService
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.edge.services.tailnet import RemovalJournal
from mobe.core.runtime.ports import (
    AllLocal, AuthoritySeed, Binding, CreateReceipt, InviteGrant, InviteReceipt, JoinReceipt,
    MemberRecord, MembershipSnapshot, Op, Readiness, RedeemInvite, RevokeReceipt, TailnetError, TailnetRow,
)
from mobe.identity import DeviceRecord, HomeBinding, JoinTokenLedger, write_device_record, write_settings_identity
from mobe.kernel import secure_private_directory
from tests.daemon.cells.runtime.cell_runtime_support import uid_for
from tests.daemon.orgfs.presence.test_orgfs_rebuild_catchup import _Bus


def key(label):
    return "nodekey:" + sha256(label.encode()).hexdigest()


def attach(target, *, peers=None, map_peer=None, redial=None):
    if not target.tailnet_id:
        return SimpleNamespace(target=target, mapped_peers=(), redialed=False)
    mapped = tuple(sorted(peers(target.tailnet_id).items())) if peers is not None else ()
    for node, address in mapped:
        assert map_peer is not None
        map_peer(node, address)
    if redial is not None:
        redial()
    return SimpleNamespace(target=target, mapped_peers=tuple(node for node, _ in mapped), redialed=redial is not None)


@dataclass
class _Stream:
    nodes: frozenset[str]
    closed: bool = False


class MemoryMesh:
    def __init__(self):
        self.bus = _Bus()
        self.devices = {}
        self.rosters = {}
        self.decisions = {}
        self.grants = {}
        self.streams = {}

    def close(self, root):
        self.streams[root].closed = True

    def print_sources(self):
        for component in (OrgNetworkService, OrgFsRuntime, _Bus, MeshPort):
            print(f"{component.__name__}={getsourcefile(component)}")


class MeshPort:
    expected_join_token: str
    home: Path

    def __init__(self, mesh, owner):
        self.mesh = mesh
        self.local = MemberRecord(owner, f"node-{owner}", key(owner + "-master"),
                                  key(owner + "-server"), f"memory://{owner}", "active")
        mesh.devices[self.local.device_id] = self.local
        self.calls = []

    def bind(self, scope):
        self.calls.append(("bind", scope))
        root = scope.tailnet_id or scope.local_scope_id
        assert scope.owns_network == (root == scope.local_scope_id)
        return Binding(scope.local_scope_id, root, root, scope.owns_network)

    def create(self, target, seed, op):
        self.calls.append(("create", target, seed, op))
        assert seed == AuthoritySeed() and op == Op(f"create-{target.local_scope_id}", 2.0)
        if target.owns_network:
            assert target.tailnet_id not in self.mesh.rosters
            self.mesh.rosters[target.tailnet_id] = {self.local.device_id: self.local}
        else:
            assert self.local.device_id in self.mesh.rosters[target.tailnet_id]
        return CreateReceipt(target, op.operation_id, created=target.owns_network)

    def invite(self, target, grant, op):
        self.calls.append(("invite", target, grant, op))
        assert grant == InviteGrant(target.local_scope_id, grant.expires_at_ms)
        assert op.deadline == 2.0 and UUID(op.operation_id).hex == op.operation_id
        authority = self.local
        assert next(iter(self.mesh.rosters[target.tailnet_id].values())) == authority
        invite_id = f"invite-{len(self.mesh.grants) + 1}"
        token = urlsafe_b64encode(sha256(invite_id.encode()).digest()).decode().rstrip("=")
        invite = dict(version=3, inviteId=invite_id, token=token, tailnetId=target.tailnet_id,
                      expiresAtMs=grant.expires_at_ms, authority=dict(
                          owner=authority.owner, deviceId=authority.device_id, address=authority.address,
                          masterPublic=authority.master_public, serverPublic=authority.server_public, controlPort=1))
        self.mesh.grants[invite_id] = invite
        self.mesh.decisions[invite_id] = dict(inviteId=invite_id, tailnetId=target.tailnet_id,
                                              spaceId=grant.space_id, generation=op.operation_id,
                                              state="issued", owner="", deviceId="", peer="",
                                              masterPublic="", serverPublic="")
        return InviteReceipt(target, op.operation_id, grant.space_id, invite_id, grant.expires_at_ms, invite)

    def join(self, target, entry, op):
        self.calls.append(("join", target, entry, op))
        invite_id = entry.invite["inviteId"]
        row = self.mesh.decisions[invite_id]
        assert entry == RedeemInvite(self.mesh.grants[invite_id])
        assert (target.local_scope_id, target.tailnet_id) == (row["spaceId"], row["tailnetId"])
        assert op == Op(f"redeem-{invite_id}", 2.0)
        if row["state"] != "issued":
            code = "INVITE_WITHDRAWN" if row["state"] == "withdrawn" else "INVITE_CONSUMED"
            raise TailnetError("closed invitation", code=code)
        if entry.invite["expiresAtMs"] <= int(datetime.now(UTC).timestamp() * 1000):
            raise TailnetError("expired invitation", code="INVITE_EXPIRED")
        roster = self.mesh.rosters[target.tailnet_id]
        peer = key(self.local.owner + "-peer")
        if target.owns_network:
            assert self.local.device_id not in roster
            authority = next(iter(roster.values()))
            roster[self.local.device_id] = replace(self.local, client_public_by_server={authority.server_public: peer})
        else:
            assert roster[self.local.device_id].state == "active"
        row.update(state="redeemed", owner=self.local.owner, deviceId=self.local.device_id,
                   peer=peer, masterPublic=self.local.master_public, serverPublic=self.local.server_public)
        self.receipt = JoinReceipt(target, op.operation_id, invite_id, True, device_id=self.local.device_id)
        return self.receipt

    def announce_join(self, receipt, *, address, deadline):
        self.calls.append(("announce", receipt, address, deadline))
        assert (receipt, address, deadline) == (self.receipt, self.local.address, 2.0)
        ledger = JoinTokenLedger(self.home / "org" / "join-consumed.json")
        assert ledger.is_consumed(sha256(self.expected_join_token.encode()).hexdigest())
        return replace(receipt, announced=True)

    def status(self, selection, deadline=None, *, refresh=False):
        assert not refresh
        self.calls.append(("status", selection, deadline))
        roots = self.mesh.rosters if isinstance(selection, AllLocal) else (selection.tailnet_id,)
        tables = []
        for root in roots:
            roster = self.mesh.rosters[root]
            authority = next(iter(roster))
            if self.local.device_id in roster:
                revision = len(roster) + sum(member.state == "tombstone" for member in roster.values())
                role = "authority" if self.local.device_id == authority else "member"
                tables.append(TailnetRow(root, role, revision, authority, True, members=tuple(roster.values())))
        return MembershipSnapshot("sidecar", selection, Readiness(True, True, True), tuple(tables))

    def candidates(self, *, tailnet_id, deadline):
        self.calls.append(("candidates", tailnet_id, deadline))
        assert deadline == 2.0
        roster = self.mesh.rosters[tailnet_id]
        assert roster[self.local.device_id].state == "active"
        return {node: member.address for node, member in roster.items()
                if node != self.local.device_id and member.state == "active"}

    def invitation_decisions(self, root, after):
        self.calls.append(("decisions", root, after))
        assert after == "" and next(iter(self.mesh.rosters[root])) == self.local.device_id
        return [dict(row) for row in self.mesh.decisions.values() if row["tailnetId"] == root], ""

    def withdraw_invitation(self, root, invite_id, generation):
        self.withdraw_invitation_receipt(root, invite_id, generation)

    def withdraw_invitation_receipt(self, root, invite_id, generation):
        self.calls.append(("withdraw", root, invite_id, generation))
        row = self.mesh.decisions[invite_id]
        assert (row["tailnetId"], row["generation"], row["state"]) == (root, generation, "redeemed")
        assert next(iter(self.mesh.rosters[root])) == self.local.device_id
        row["state"] = "withdrawn"
        return dict(row)

    def revoke_devices(self, target, selection, op):
        self.calls.append(("revoke_devices", target, selection, op))
        assert target.owns_network and selection.confirmed and selection.authority_device_id == self.local.device_id
        device_id, = selection.device_ids
        self._revoke(target.tailnet_id, device_id, selection.expected_revision)
        return RevokeReceipt(target, op.operation_id, "", "complete", True, selection.device_ids,
                             result={"revision": selection.expected_revision + 1})

    def revoke_withdrawn_device(self, root, device_id, revision, op):
        self.calls.append(("revoke", root, device_id, revision, op))
        assert op.deadline == 1.0
        self._revoke(root, device_id, revision)

    def _revoke(self, root, device_id, revision):
        roster = self.mesh.rosters[root]
        assert next(iter(roster)) == self.local.device_id != device_id
        assert revision == len(roster)
        assert roster[device_id].state == "active"
        roster[device_id] = replace(roster[device_id], state="tombstone", address="", client_public_by_server={})
        self.mesh.close(root)

    def connect(self, node, address):
        self.calls.append(("connect", node, address))
        assert address == self.mesh.devices[node].address
        nodes = frozenset((node, self.local.device_id))
        assert len(nodes) == 2
        for root, roster in self.mesh.rosters.items():
            if all(device in roster and roster[device].state == "active" for device in nodes):
                self.mesh.streams.setdefault(root, _Stream(nodes))
                return 41000
        raise PermissionError(address)

    def online(self, node):
        nodes = {self.local.device_id, node}
        return any(not stream.closed and stream.nodes == nodes for stream in self.mesh.streams.values())

    def peers(self):
        return tuple(node for node in self.mesh.devices if node != self.local.device_id)

    def connected(self):
        return any(self.online(node) for node in self.peers())

    def owner_hint(self, node):
        return f"user:{self.mesh.devices[node].owner}" if node == self.local.device_id or self.online(node) else None


def assemble(stack, tmp_path, mesh, owner, *, redial=None):
    port = MeshPort(mesh, owner)
    local = port.local
    port.home = home = tmp_path / local.device_id
    state = secure_private_directory(home / "state", create=True)
    user_id, issuer = uid_for(f"user:{owner}"), "https://issuer.invalid"
    write_settings_identity(owner, mode="oidc", issuer=issuer, user_id=user_id,
                            home_account=HomeBinding(issuer, user_id, owner), environ={}, mobe_home=home)
    write_device_record(home, DeviceRecord(local.device_id, owner, local.server_public, local.master_public))
    runtime = OrgFsRuntime(state, node_id=local.device_id, author=f"user:{owner}", device_owner_hint=port.owner_hint,
                           actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    stack.callback(runtime.close)
    session = mesh.bus.session(local.device_id)
    send, query = session.put, session.query
    session.put = lambda key, payload: send(key, payload) if port.connected() else None
    session.query = lambda key_expr, payload, **options: query(key_expr, payload, **options) if port.connected() else []
    runtime.bind_transport(session, supplier_online=port.online, holder_candidates=port.peers)
    app = SimpleNamespace(mobe_home=home, state_dir=state, owner=owner, user_id=user_id, user_issuer=issuer,
                          node_id=local.device_id, _orgfs_runtime=runtime, _require_orgfs_runtime=lambda: runtime,
                          _tailnet_service=port, _forwarding_supervisor=port, _log=lambda *args, **kwargs: print(args, kwargs))
    app.resolve_cell_runtime = lambda: cell_runtime(app)
    app.current_cell_runtime = lambda: getattr(app, "_cell_runtime", None)
    stack.callback(close_cell_runtime, app)
    service = OrgNetworkService(attach=attach, removals=RemovalJournal(home, port), fs=runtime.facade,
                                home=home, owner=owner, node_id=local.device_id,
                                invalid_devices=InvalidDeviceDiagnostics(), tailnet=port, membership_timeout=2.0,
                                read_own_address=lambda: local.address, map_peer=port.connect, request_redial=redial,
                                join_timeout_seconds=3.0,
                                ensure_owner_cell=lambda org, space_id: ensure_owner_org_cell(app, org=org, space_id=space_id))
    return app, port, service, session
