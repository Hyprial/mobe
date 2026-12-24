# Decision record (tailnet-module-unification slice 1, 2026-12-12):
# - Fail-first regression suite pinning slice 1 of
#   docs/design/tailnet-module-unification-2026-12-12.md sections 2-4:
#   bind (owning/inherited neutral Scope + missing/same-ID inherited metadata refusal),
#   status (bounded/all vs single, unavailable vs empty vs timeout vs
#   MEMBERSHIP_NOT_INITIALIZED), create (stable receipt replay across
#   interruption before and after sidecar commit, sub no-op), normal
#   org.create / org.repair / org.network / org.list wiring, single per-home
#   instance across actual consumers, removal of old forwarding.membership
#   resolve export, and absence of public tailnet.* daemon methods.
"""Slice 1 regression tests for unified tailnet bind, status, create, and wiring."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.identity import DeviceRecord, ORG_META_DOC, write_device_record
from tests.support.org_keys.service import OrgNetworkApp
from tests.support.identity.cell_runtime import CellRuntimeApp
from tests.support.tailnet_membership import FakeMembershipSidecar
from tests.support.org_keys import create_params, org_key


def _seed_device(home: Path, sidecar: FakeMembershipSidecar) -> DeviceRecord:
    row = sidecar.local
    record = DeviceRecord(
        device_id=row["deviceId"],
        owner=row["owner"],
        client_public=row["masterPublic"],
        server_public=row["serverPublic"],
        key_generation=1,
    )
    write_device_record(home, record)
    return record


def test_old_resolve_export_is_removed_from_forwarding_membership() -> None:
    from mobe.core.edge.services.forwarding import membership

    for module in (membership, membership.impl):
        for name in ("resolve", "MembershipTarget", "TargetKind"):
            assert not hasattr(module, name)
            assert name not in module.__all__


def test_forwarding_redemption_module_is_retired() -> None:
    from importlib.util import find_spec

    assert find_spec("mobe.core.edge.services.forwarding.membership.migration") is None


def test_runtime_ports_exports_tailnet_contracts() -> None:
    import mobe.core.runtime.ports as ports
    from mobe.core.runtime.ports import (
        AllLocal,
        AuthoritySeed,
        Binding,
        CreateReceipt,
        DeviceKeyMaterial,
        MembershipSnapshot,
        Op,
        PreparedSpaceImport,
        Scope,
        TailnetBindPort,
        TailnetCreatePort,
        TailnetDeviceKeyPort,
        TailnetError,
        TailnetPort,
        TailnetStatusPort,
    )

    assert all(
        symbol is not None
        for symbol in (
            AllLocal,
            AuthoritySeed,
            Binding,
            CreateReceipt,
            DeviceKeyMaterial,
            MembershipSnapshot,
            Op,
            PreparedSpaceImport,
            Scope,
            TailnetBindPort,
            TailnetCreatePort,
            TailnetDeviceKeyPort,
            TailnetError,
            TailnetPort,
            TailnetStatusPort,
        )
    )
    for retired in ("BindingKind", "UserCell", "RootSpace", "SubSpace"):
        assert not hasattr(ports, retired)
        assert retired not in ports.__all__
    assert not hasattr(ports, "bind_scope")
    assert issubclass(ForwardingSidecarError, TailnetError)


@pytest.mark.parametrize(
    ("scope_factory", "expected"),
    [
        (
            lambda: __import__("mobe.core.runtime.ports", fromlist=["Scope"]).Scope(
                local_scope_id="space-root"
            ),
            ("space-root", "space-root", "space-root", True),
        ),
        (
            lambda: __import__("mobe.core.runtime.ports", fromlist=["Scope"]).Scope(
                local_scope_id="space-root",
                tailnet_id="space-root",
                owns_network=True,
            ),
            ("space-root", "space-root", "space-root", True),
        ),
        (
            lambda: __import__("mobe.core.runtime.ports", fromlist=["Scope"]).Scope(
                local_scope_id="space-child",
                tailnet_id="space-root",
                owns_network=False,
                parent_scope_id="space-root",
            ),
            ("space-child", "space-root", "space-root", False),
        ),
        (
            lambda: __import__("mobe.core.runtime.ports", fromlist=["Scope"]).Scope(
                local_scope_id="space-grandchild",
                tailnet_id="space-root",
                owns_network=False,
                parent_scope_id="space-child",
            ),
            ("space-grandchild", "space-root", "space-root", False),
        ),
    ],
)
def test_bind_table_owning_and_inherited_scopes(
    tmp_path: Path, scope_factory: Any, expected: tuple[Any, ...]
) -> None:
    from mobe.core.edge.services.tailnet import TailnetService

    rpc_calls: list[tuple[str, dict[str, Any]]] = []

    def fail_rpc(op: str, params: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        rpc_calls.append((op, dict(params)))
        raise AssertionError("bind must not perform sidecar I/O")

    service = TailnetService(home=tmp_path, rpc=fail_rpc)
    scope = scope_factory()
    first = service.bind(scope)
    second = service.bind(scope)
    assert first == second
    assert not hasattr(first, "kind")
    assert (
        first.local_scope_id,
        first.network_owner_id,
        first.tailnet_id,
        first.owns_network,
    ) == expected
    assert first.to_dict() == {
        "localScopeId": expected[0],
        "networkOwnerId": expected[1],
        "tailnetId": expected[2],
        "ownsNetwork": expected[3],
    }
    assert rpc_calls == []


@pytest.mark.parametrize(
    "bad_scope_factory",
    [
        lambda p: p.Scope(local_scope_id=""),
        lambda p: p.Scope(local_scope_id=" space-root "),
        lambda p: p.Scope(local_scope_id="space-root", tailnet_id="space-other", owns_network=True),
        lambda p: p.Scope(local_scope_id="space-root", parent_scope_id="space-parent", owns_network=True),
        lambda p: p.Scope(local_scope_id="", tailnet_id="space-root", owns_network=False),
        lambda p: p.Scope(local_scope_id="space-child", tailnet_id=None, owns_network=False),
        lambda p: p.Scope(local_scope_id="space-child", tailnet_id="", owns_network=False),
        lambda p: p.Scope(local_scope_id="space-child", tailnet_id="   ", owns_network=False),
        lambda p: p.Scope(local_scope_id="space-child", tailnet_id="space-child", owns_network=False),
        lambda p: p.Scope(local_scope_id="space-child", tailnet_id="space-root", owns_network=False, parent_scope_id=""),
        lambda p: p.Scope(local_scope_id="space-child", tailnet_id="space-root", owns_network=False, parent_scope_id="space-child"),
    ],
)
def test_bind_rejects_missing_or_invalid_inherited_metadata(
    tmp_path: Path, bad_scope_factory: Any
) -> None:
    import mobe.core.runtime.ports as ports
    from mobe.core.edge.services.tailnet import TailnetService

    service = TailnetService(
        home=tmp_path,
        rpc=lambda *_args, **_kwargs: pytest.fail("invalid bind must not call sidecar"),
    )
    with pytest.raises(ValueError):
        service.bind(bad_scope_factory(ports))

    with pytest.raises(ValueError):
        ports.Binding(
            local_scope_id="space-child",
            network_owner_id="space-root",
            tailnet_id="space-root",
            owns_network=True,
        )


def test_inherited_scope_create_never_initializes_tailnet(tmp_path: Path) -> None:
    from mobe.core.edge.services.tailnet import TailnetService, receipt_path
    from mobe.core.runtime.ports import AuthoritySeed, Op, Scope

    calls: list[str] = []

    def fail_rpc(op: str, params: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        calls.append(op)
        raise AssertionError(f"inherited scope create must not invoke {op}")

    service = TailnetService(home=tmp_path, rpc=fail_rpc)
    binding = service.bind(
        Scope(
            local_scope_id="space-child",
            tailnet_id="space-root",
            owns_network=False,
            parent_scope_id="space-root",
        )
    )
    receipt = service.create(binding, AuthoritySeed(), Op(operation_id="create-space-child"))
    assert receipt.created is False
    assert receipt.already_initialized is False
    assert receipt.announced is False
    assert receipt.target == binding
    assert calls == []
    assert not receipt_path(tmp_path, "space-child").exists()


def test_status_distinguishes_all_empty_unavailable_single_and_timeout(tmp_path: Path) -> None:
    from mobe.core.edge.services.tailnet import TailnetService
    from mobe.core.runtime.ports import AllLocal, Binding, Scope, TailnetError

    unavailable_service = TailnetService(home=tmp_path, get_supervisor=lambda: None)
    unavail_snap = unavailable_service.status(AllLocal(), deadline=1.0)
    assert unavail_snap.source == "unavailable"
    assert unavail_snap.tailnets == ()
    assert unavail_snap.readiness.sidecar is False

    sidecar = FakeMembershipSidecar()
    _seed_device(tmp_path, sidecar)
    service = TailnetService(
        home=tmp_path,
        rpc=sidecar.membership_request,
        own_address=lambda: sidecar.local["address"],
    )

    empty_snap = service.status(AllLocal(), deadline=2.5)
    assert empty_snap.source == "sidecar"
    assert empty_snap.tailnets == ()
    assert sidecar.timeouts[-1] == ("membership-status", 2.5)

    capped_snap = service.status(AllLocal(), deadline=999.0)
    assert capped_snap.source == "sidecar"
    assert sidecar.timeouts[-1][1] == 10.0

    missing_binding = service.bind(Scope(local_scope_id="space-unknown"))
    with pytest.raises(TailnetError) as missing:
        service.status(missing_binding, deadline=1.5)
    assert missing.value.code == "MEMBERSHIP_NOT_INITIALIZED"
    assert sidecar.timeouts[-1] == ("membership-status", 1.5)

    with pytest.raises(ValueError):
        service.status(
            Binding(
                local_scope_id="space-orphan",
                network_owner_id="",
                tailnet_id="",
                owns_network=False,
            )
        )

    sidecar.seed("space-root", members=[sidecar.local])
    single_binding = service.bind(Scope(local_scope_id="space-root"))
    single_snap = service.status(single_binding, deadline=1.0)
    assert single_snap.source == "sidecar"
    assert len(single_snap.tailnets) == 1
    assert single_snap.tailnets[0].tailnet_id == "space-root"
    assert single_snap.tailnets[0].role == "authority"
    assert single_snap.tailnets[0].member_ready is True

    sidecar.failures["membership-status"] = "MEMBERSHIP_SIDECAR_TIMEOUT"
    with pytest.raises(TailnetError) as timed_out:
        service.status(AllLocal(), deadline=1.0)
    assert timed_out.value.code == "MEMBERSHIP_SIDECAR_TIMEOUT"


def test_interrupted_create_replays_stable_receipt_and_produces_one_tailnet(
    tmp_path: Path,
) -> None:
    from mobe.core.edge.services.tailnet import TailnetService, receipt_path
    from mobe.core.runtime.ports import AuthoritySeed, Op, Scope, TailnetError

    sidecar = FakeMembershipSidecar()
    _seed_device(tmp_path, sidecar)
    drop_once = {"before_commit": True, "after_commit": True}

    def flaky_rpc(op: str, params: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        if op == "membership-init" and drop_once["before_commit"]:
            drop_once["before_commit"] = False
            raise ForwardingSidecarError("transient failure before commit", code="AUTHORITY_UNREACHABLE")
        result = sidecar.membership_request(op, params, timeout=timeout)
        if op == "membership-init" and drop_once["after_commit"]:
            drop_once["after_commit"] = False
            raise ForwardingSidecarError("lost reply after commit", code="AUTHORITY_UNREACHABLE")
        return result

    service = TailnetService(
        home=tmp_path,
        rpc=flaky_rpc,
        own_address=lambda: sidecar.local["address"],
    )
    binding = service.bind(Scope(local_scope_id="space-root"))
    op = Op(operation_id="create-space-root", deadline=5.0)

    with pytest.raises(TailnetError) as first_err:
        service.create(binding, AuthoritySeed(), op)
    assert first_err.value.code == "AUTHORITY_UNREACHABLE"
    disk_receipt = json.loads(receipt_path(tmp_path, "space-root").read_text())
    assert disk_receipt["state"] == "pending"
    assert disk_receipt["params"]["operationId"] == "create-space-root"
    assert "space-root" not in sidecar.tailnets

    with pytest.raises(TailnetError) as second_err:
        service.create(binding, AuthoritySeed(), op)
    assert second_err.value.code == "AUTHORITY_UNREACHABLE"
    assert "space-root" in sidecar.tailnets
    assert json.loads(receipt_path(tmp_path, "space-root").read_text())["state"] == "pending"

    completed = service.create(binding, AuthoritySeed(), op)
    assert completed.created is True
    assert completed.already_initialized is False
    assert completed.announced is True
    assert completed.operation_id == "create-space-root"
    assert json.loads(receipt_path(tmp_path, "space-root").read_text())["state"] == "complete"
    assert list(sidecar.tailnets.keys()) == ["space-root"]

    init_calls = [params for name, params in sidecar.calls if name == "membership-init"]
    assert len(init_calls) == 2
    assert {params["operationId"] for params in init_calls} == {"create-space-root"}

    again = service.create(binding, AuthoritySeed(), op)
    assert again.created is False
    assert again.already_initialized is True
    assert again.announced is False
    assert len([name for name, _ in sidecar.calls if name == "membership-init"]) == 2


def test_no_public_tailnet_daemon_methods_added() -> None:
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    tailnet_methods = [
        name for name in METHOD_REGISTRY.names if name.startswith("tailnet.")
    ]
    assert tailnet_methods == []


def test_prepared_startup_imports_never_call_app_or_orgfs(tmp_path: Path) -> None:
    from mobe.core.edge.services.tailnet import TailnetService, receipt_path
    from mobe.core.runtime.ports import PreparedSpaceImport

    sidecar = FakeMembershipSidecar(owner="alice", device_id="node-a", now_ms=None)
    _seed_device(tmp_path, sidecar)
    events: list[tuple[str, str, str, dict[str, Any]]] = []
    tailnet = TailnetService(
        home=tmp_path,
        rpc=sidecar.membership_request,
        own_address=lambda: sidecar.local["address"],
        logger=lambda level, domain, event, **fields: events.append(
            (level, domain, event, fields)
        ),
    )
    spaces = (
        PreparedSpaceImport(
            space_id="space-deleted",
            org="group-deleted",
            owner="user:alice",
            skip_reason="org-deleted",
        ),
        PreparedSpaceImport(
            space_id="space-inherited",
            org="group-child",
            owner="user:alice",
            skip_reason="inherited-tailnet",
        ),
        PreparedSpaceImport(
            space_id="space-live",
            org="group-live",
            owner="user:alice",
            members=(dict(sidecar.local),),
            diagnostics={"sourceDigest": "digest-live"},
        ),
    )
    plans = tailnet.plan_startup_imports(spaces=spaces)
    assert [plan["tailnetId"] for plan in plans] == ["space-live"]
    tailnet.replay_startup_receipts(plans=plans)
    assert "space-live" in sidecar.tailnets
    assert "space-deleted" not in sidecar.tailnets
    assert "space-inherited" not in sidecar.tailnets
    assert json.loads(receipt_path(tmp_path, "space-live").read_text())["state"] == "complete"
    skipped = {
        fields["spaceId"]: fields["reason"]
        for _lvl, _dom, event, fields in events
        if event == "membership.migration.skipped"
    }
    assert skipped == {
        "space-deleted": "org-deleted",
        "space-inherited": "inherited-tailnet",
    }


def test_mesh_exposes_address_but_not_device_keys():
    from mobe.core.edge.services.tailnet import TailnetService
    from mobe.core.runtime.ports import TailnetDeviceKeyPort, TailnetPort

    assert hasattr(TailnetPort, 'read_own_address') and hasattr(TailnetService, 'read_own_address')
    assert not hasattr(TailnetDeviceKeyPort, 'read_own_address')
    for name in ('read_device_identity', 'set_signing_key', 'dm_seal', 'dm_open'):
        assert hasattr(TailnetDeviceKeyPort, name)
        assert not hasattr(TailnetPort, name) and not hasattr(TailnetService, name)


def test_device_keys_follow_the_current_supervisor(tmp_path):
    from mobe.core.app.composition.tailnet import build_tailnet_service

    calls = []

    def supervisor(label):
        def request(op, params, *, timeout):
            calls.append((label, op, params, timeout))
            return params if label != 'wrong' else {}
        return SimpleNamespace(membership_request=request)

    app = SimpleNamespace(mobe_home=tmp_path, _forwarding_supervisor=None)
    app._tailnet_service = build_tailnet_service(app)
    keys = app._device_keys
    assert keys.read_device_identity() is None
    _seed_device(tmp_path, FakeMembershipSidecar(owner='alice', device_id='node-a', now_ms=1))
    assert keys.read_device_identity().device_id == 'node-a'
    assert calls == []
    app._forwarding_supervisor = supervisor('first')
    keys.set_signing_key('uid', 'public', deadline=1.0)
    app._forwarding_supervisor = supervisor('next')
    payload = {'binding': 'opaque'}
    assert keys.dm_seal(payload, deadline=0.75) == payload
    assert keys.dm_open(payload, deadline=0.75) == payload
    keys.set_signing_key('uid', 'public', deadline=1.0)
    assert calls == [
        ('first', 'signing-key-set', {'deviceUid': 'uid', 'publicKey': 'public'}, 1.0),
        ('next', 'dm-seal', payload, 0.75), ('next', 'dm-open', payload, 0.75),
        ('next', 'signing-key-set', {'deviceUid': 'uid', 'publicKey': 'public'}, 1.0),
    ]
    app._forwarding_supervisor = supervisor('wrong')
    with pytest.raises(ForwardingSidecarError) as mismatch:
        keys.set_signing_key('uid', 'public', deadline=1.0)
    assert mismatch.value.code == 'BAD_REQUEST'
    app._forwarding_supervisor = None
    with pytest.raises(ForwardingSidecarError) as missing:
        keys.dm_open(payload)
    assert missing.value.code == 'MEMBERSHIP_NOT_INITIALIZED' and len(calls) == 5


def test_single_per_home_tailnet_instance_wired_across_daemon_consumers(
    tmp_path: Path,
) -> None:
    from mobe.core.app.application import DaemonApplication
    from mobe.core.domain.cells.kinds.org.network.ipc import (
        _build_service,
        directory_peers_for_app,
        ipc_org_network,
    )
    from mobe.core.domain.cells.service_grants.enforcement.wiring import build_enforcer
    from mobe.core.edge.services.tailnet import TailnetService

    sidecar = FakeMembershipSidecar(owner="alice", device_id="node-a", now_ms=None)
    _seed_device(tmp_path, sidecar)
    sidecar.seed("space-root", members=[sidecar.local])

    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    app = DaemonApplication(
        state_dir=state_dir,
        socket_path=tmp_path / "daemon.sock",
        node_id="node-a",
        mobe_home=tmp_path,
        owner="alice",
        routine_runtime_factory=lambda _deps: None,
        routine_text_loader=lambda _path: "",
    )
    try:
        tailnet = app._tailnet_service
        assert isinstance(tailnet, TailnetService)
        assert app._require_tailnet_service() is tailnet

        fake_fs = SimpleNamespace(spaces=lambda: [], members=lambda _sid: [])
        app._orgfs_runtime = SimpleNamespace(
            facade=fake_fs,
            _session=None,
            close=lambda: None,
        )
        service = _build_service(app)
        assert service._tailnet is tailnet

        app._forwarding_supervisor = SimpleNamespace(
            membership_request=sidecar.membership_request,
            state="running",
            failures=0,
            current_pid=1234,
            endpoints=lambda: None,
            close=lambda: None,
            last_membership_observation={
                "sidecarPid": 1234,
                "observedMonotonic": 0.0,
                "readiness": {"sidecar": True, "control": True},
                "tailnets": [],
            },
        )
        enforcer = build_enforcer(app)
        assert enforcer._tailnet is tailnet
        roster = enforcer._read_roster()
        assert roster is not None
        assert [row["tailnetId"] for row in roster["tailnets"]] == ["space-root"]
        assert directory_peers_for_app(app) == {}
        assert ipc_org_network(app, {"peerKey": "nodekey:unknown"}) == {"owner": None}
        assert app._forwarding_status_json()["readiness"]["sidecar"] is True
    finally:
        app._close()


def test_normal_org_create_repair_and_network_bounded_probe_via_tailnet_port(
    tmp_path: Path,
) -> None:
    from mobe.core.domain.cells.kinds.org.network.ipc import (
        ipc_org_create,
        ipc_org_list,
        ipc_org_network,
        ipc_org_repair,
    )
    from mobe.core.domain.cells.kinds.org.network.lifecycle.binding import (
        NETWORK_STATUS_PROBE_SECONDS,
        TAILNET_STATUS_UNAVAILABLE,
    )
    from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
    from mobe.core.edge.services.tailnet import TailnetService, receipt_path
    from mobe.identity import address_path

    runtime = OrgFsRuntime(tmp_path / "state", node_id="node-a", author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    try:
        sidecar = FakeMembershipSidecar(owner="alice", device_id="node-a", now_ms=None)
        _seed_device(tmp_path, sidecar)
        address_path(tmp_path).write_text(sidecar.local["address"])
        tailnet = TailnetService(
            home=tmp_path,
            get_supervisor=lambda: sidecar,
        )
        app = CellRuntimeApp(
            mobe_home=tmp_path,
            node_id="node-a",
            owner="alice",
            network_isolated=False,
            _forwarding_supervisor=sidecar,
            _attach_org_peers=OrgNetworkApp._attach_org_peers,
            _removal_journal=OrgNetworkApp._removal_journal,
            _tailnet_service=tailnet,
            _require_orgfs_runtime=lambda: runtime,
            _start_forwarding_supervisor=lambda: None,
            _forwarding_status_json=lambda: {"policy": "auto", "peers": []},
            _log=lambda *_args, **_fields: None,
        )

        created = ipc_org_create(app, create_params(org_key("root")))
        root_space_id = created["spaceId"]
        assert created["tailnetInitialized"] is True
        assert root_space_id in sidecar.tailnets
        assert json.loads(receipt_path(tmp_path, root_space_id).read_text())["state"] == "complete"

        sub = ipc_org_create(app, create_params(org_key("dept"), org_key("root")))
        assert sub["tailnetId"] == root_space_id
        assert sub["spaceId"] not in sidecar.tailnets
        assert not receipt_path(tmp_path, sub["spaceId"]).exists()

        grandchild = ipc_org_create(app, create_params(org_key("team"), org_key("dept")))
        assert grandchild["tailnetId"] == root_space_id
        assert grandchild["spaceId"] not in sidecar.tailnets

        listing = {row["org"]: row for row in ipc_org_list(app, {})["orgs"]}
        assert listing[org_key("root")]["authorityDevice"] is True
        assert listing[org_key("dept")]["tailnetId"] == root_space_id
        assert listing[org_key("team")]["tailnetId"] == root_space_id

        runtime.facade.remove(root_space_id, ORG_META_DOC)
        preview = ipc_org_repair(app, {"org": org_key("root"), "apply": False})
        assert len(preview["candidates"]) == 1
        assert preview["candidates"][0]["repairable"] is True
        init_before = len([op for op, _ in sidecar.calls if op == "membership-init"])
        repaired = ipc_org_repair(app, {"org": org_key("root"), "apply": True})
        assert len(repaired["repaired"]) == 1
        assert len([op for op, _ in sidecar.calls if op == "membership-init"]) == init_before

        sidecar.timeouts.clear()
        sidecar.failures["membership-status"] = "MEMBERSHIP_SIDECAR_TIMEOUT"
        view = ipc_org_network(app, {"org": org_key("root")})
        assert sidecar.timeouts == [("membership-status", NETWORK_STATUS_PROBE_SECONDS)]
        assert any(
            item["org"] == org_key("root") and item["reason"] == TAILNET_STATUS_UNAVAILABLE
            for item in view["dataProblems"]
        )
    finally:
        runtime.close()
