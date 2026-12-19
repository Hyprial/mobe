# Decision record (tailnet-module-unification slice 3, 2026-12-13):
# - Fail-first unit and public-entry tests for TailnetLeavePort, LeaveReceipt,
#   LocalReferences, LeaveReason, and org.leave caller wiring.
# - Covers exclusive root forget (local and deleted), absent vs unavailable and
#   status-read failure distinction, authority-pin refusal and error provenance,
#   shared-reference and inherited non-owning zero-RPC no-op, no duplicate local
#   redemption cleanup across leave_settle and leave_complete, last sub-org
#   exclusive cleanup, neutral Scope routing, and retirement of the old
#   _detach_tailnet helper.
"""Focused tests for unified tailnet leave port and org.leave caller wiring."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from dataclasses import FrozenInstanceError
import json
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network.ipc import (
    ipc_org_create,
    ipc_org_invite,
    ipc_org_join,
    ipc_org_leave,
)
from mobe.core.domain.cells.kinds.org.network.tailnet import TailnetLifecycle
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.edge.services.tailnet import (
    TailnetService,
    degraded_redemption_path,
    durable_json_write,
    pin_authority,
    receipt_path,
    record_degraded_redemption,
)
from mobe.core.runtime.ports import (
    Binding,
    LeaveReason,
    LeaveReceipt,
    LocalReferences,
    Op,
    Scope,
    TailnetError,
    TailnetLeavePort,
    TailnetPort,
)
from mobe.kernel import DaemonRequestError

from tests.daemon.org.cell_actor.replica_support import link_replicas
from tests.daemon.org.cell_actor.test_org_cell_actor import (
    ALICE_DEVICE_UID,
    ALICE_OWNER,
    ALICE_UID,
    BOB_DEVICE_UID,
    BOB_OWNER,
    BOB_UID,
    _OrgApp,
)
from tests.support.org_keys import create_params, org_key


def _seed_receipt(home: Path, tailnet_id: str) -> Path:
    path = receipt_path(home, tailnet_id)
    durable_json_write(
        path,
        {
            "state": "complete",
            "params": {"tailnetId": tailnet_id, "operationId": "init-1"},
        },
    )
    return path


def test_runtime_ports_exports_leave_contracts() -> None:
    import mobe.core.runtime.ports as ports

    for name in (
        "LeaveReason",
        "LocalReferences",
        "LeaveReceipt",
        "TailnetLeavePort",
        "TailnetPort",
    ):
        assert hasattr(ports, name)
        assert name in ports.__all__
    assert TailnetLeavePort in TailnetPort.__mro__
    assert LeaveReason is not None
    assert hasattr(TailnetService, "leave")
    assert hasattr(TailnetService, "authority_pin")
    assert hasattr(TailnetService, "clear_local_redemption")

    refs = LocalReferences(other_tailnet_ids=("space-a", "space-b"))
    assert refs.other_tailnet_ids == ("space-a", "space-b")
    with pytest.raises(FrozenInstanceError):
        refs.other_tailnet_ids = ()  # type: ignore[misc]

    binding = Binding(
        local_scope_id="space-root",
        network_owner_id="space-root",
        tailnet_id="space-root",
        owns_network=True,
    )
    receipt = LeaveReceipt(
        target=binding,
        operation_id="op-1",
        reason="local",
        tailnet_unchanged=False,
        tailnet_forgotten=True,
        absent=False,
        cleared_local_state=True,
        result={"tailnetId": "space-root", "forgotten": True},
    )
    assert isinstance(receipt.result, MappingProxyType)
    with pytest.raises(TypeError):
        receipt.result["forgotten"] = False  # type: ignore[index]


def test_leave_root_exclusive_forgets_left_and_clears_local_state_once(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, dict[str, Any], float | None]] = []

    def rpc(
        op: str, params: dict[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        calls.append((op, dict(params), timeout))
        return {"tailnetId": params["tailnetId"], "forgotten": True}

    service = TailnetService(home=tmp_path, rpc=rpc)
    target = service.bind(Scope(local_scope_id="space-root"))
    root_receipt = _seed_receipt(tmp_path, "space-root")
    other_receipt = _seed_receipt(tmp_path, "space-other")
    record_degraded_redemption(
        tmp_path,
        tailnet_id="space-root",
        invite_id="inv-1",
        code="AUTHORITY_UNREACHABLE",
        error="offline",
    )
    assert degraded_redemption_path(tmp_path).exists()

    receipt = service.leave(
        target,
        "local",
        LocalReferences(other_tailnet_ids=("space-other",)),
        Op(operation_id="op-leave-root", deadline=3.5),
        clear_local_state=True,
    )

    assert receipt == LeaveReceipt(
        target=target,
        operation_id="op-leave-root",
        reason="local",
        tailnet_unchanged=False,
        tailnet_forgotten=True,
        absent=False,
        cleared_local_state=True,
        result={"tailnetId": "space-root", "forgotten": True},
    )
    assert calls == [
        (
            "tailnet-forget",
            {
                "operationId": "op-leave-root",
                "tailnetId": "space-root",
                "left": True,
            },
            3.5,
        )
    ]
    assert not root_receipt.exists()
    assert not degraded_redemption_path(tmp_path).exists()
    assert other_receipt.exists()

    kept_receipt = _seed_receipt(tmp_path, "space-root")
    record_degraded_redemption(
        tmp_path,
        tailnet_id="space-other",
        invite_id="inv-2",
        code="AUTHORITY_UNREACHABLE",
        error="offline",
    )
    no_clear = service.leave(
        target,
        "local",
        LocalReferences(),
        Op(operation_id="op-leave-no-clear"),
        clear_local_state=False,
    )
    assert no_clear.tailnet_unchanged is False
    assert no_clear.tailnet_forgotten is True
    assert no_clear.cleared_local_state is False
    assert kept_receipt.exists()
    assert degraded_redemption_path(tmp_path).exists()


def test_leave_deleted_reason_sends_org_deleted_and_never_shutdown(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        calls.append((op, dict(params)))
        return {"tailnetId": params["tailnetId"], "forgotten": True}

    service = TailnetService(home=tmp_path, rpc=rpc)
    target = service.bind(Scope(local_scope_id="space-del"))
    saved = _seed_receipt(tmp_path, "space-del")

    receipt = service.leave(
        target,
        "deleted",
        LocalReferences(),
        Op(operation_id="forget-space-del"),
    )

    assert receipt == LeaveReceipt(
        target=target,
        operation_id="forget-space-del",
        reason="deleted",
        tailnet_unchanged=False,
        tailnet_forgotten=True,
        absent=False,
        cleared_local_state=True,
        result={"tailnetId": "space-del", "forgotten": True},
    )
    assert calls == [
        (
            "tailnet-forget",
            {
                "operationId": "forget-space-del",
                "tailnetId": "space-del",
                "orgDeleted": True,
            },
        )
    ]
    assert all(op != "tailnet-shutdown" for op, _ in calls)
    assert not saved.exists()


def test_leave_absent_from_sidecar_vs_unavailable_and_error_provenance(
    tmp_path: Path,
) -> None:
    root_target = TailnetService(home=tmp_path).bind(Scope(local_scope_id="space-root"))

    unwired_receipt = _seed_receipt(tmp_path, "space-root")
    unwired = TailnetService(home=tmp_path)
    with pytest.raises(TailnetError) as unavailable:
        unwired.leave(
            root_target,
            "local",
            LocalReferences(),
            Op(operation_id="op-unwired"),
        )
    assert unavailable.value.code == "MEMBERSHIP_NOT_INITIALIZED"
    assert unwired_receipt.exists()

    def absent_rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        assert op == "tailnet-forget"
        raise ForwardingSidecarError("absent", code="MEMBERSHIP_NOT_INITIALIZED")

    absent_service = TailnetService(home=tmp_path, rpc=absent_rpc)
    absent_outcome = absent_service.leave(
        root_target,
        "local",
        LocalReferences(),
        Op(operation_id="op-absent"),
    )
    assert absent_outcome == LeaveReceipt(
        target=root_target,
        operation_id="op-absent",
        reason="local",
        tailnet_unchanged=False,
        tailnet_forgotten=True,
        absent=True,
        cleared_local_state=True,
        result={"tailnetId": "space-root", "forgotten": True, "absent": True},
    )
    assert not unwired_receipt.exists()

    for code, details in (
        ("LAST_AUTHORITY_REFUSED", {"authorityDeviceId": "node-a"}),
        ("MEMBERSHIP_SIDECAR_TIMEOUT", {"operation": "tailnet-forget"}),
    ):
        protected = _seed_receipt(tmp_path, "space-root")
        record_degraded_redemption(
            tmp_path,
            tailnet_id="space-root",
            invite_id="inv-1",
            code="AUTHORITY_UNREACHABLE",
            error="offline",
        )

        def failing_rpc(
            _op: str,
            _params: dict[str, Any],
            *,
            _code: str = code,
            _details: dict[str, Any] = details,
        ) -> dict[str, Any]:
            raise ForwardingSidecarError("failed", code=_code, details=_details)

        failing = TailnetService(home=tmp_path, rpc=failing_rpc)
        with pytest.raises(TailnetError) as caught:
            failing.leave(
                root_target,
                "local",
                LocalReferences(),
                Op(operation_id=f"op-{code}"),
            )
        assert caught.value.code == code
        assert caught.value.details == details
        assert protected.exists()
        assert degraded_redemption_path(tmp_path).exists()


def test_leave_supervisor_disappearing_between_resolutions_never_claims_absent(
    tmp_path: Path,
) -> None:
    root_target = TailnetService(home=tmp_path).bind(Scope(local_scope_id="space-root"))
    saved = _seed_receipt(tmp_path, "space-root")
    record_degraded_redemption(
        tmp_path,
        tailnet_id="space-root",
        invite_id="inv-race",
        code="AUTHORITY_UNREACHABLE",
        error="offline",
    )

    calls: list[str] = []

    class _LiveSupervisor:
        def membership_request(
            self, op: str, params: dict[str, Any], *, timeout: float | None = None
        ) -> dict[str, Any]:
            calls.append(op)
            if op == "membership-status":
                return {"readiness": {"sidecar": True, "control": True, "member": True}, "tailnets": []}
            return {"tailnetId": params["tailnetId"], "forgotten": True}

    resolutions = 0

    def disappearing_after_first():
        nonlocal resolutions
        resolutions += 1
        return _LiveSupervisor() if resolutions == 1 else None

    raced = TailnetService(home=tmp_path, get_supervisor=disappearing_after_first)
    assert raced._rpc.available() is True
    assert resolutions == 1

    with pytest.raises(TailnetError) as caught:
        raced.leave(
            root_target,
            "local",
            LocalReferences(),
            Op(operation_id="op-supervisor-race"),
        )
    assert isinstance(caught.value, ForwardingSidecarError)
    assert caught.value.code == "MEMBERSHIP_NOT_INITIALIZED"
    assert resolutions == 2
    assert calls == []
    assert saved.exists()
    assert degraded_redemption_path(tmp_path).exists()

    single_resolutions = 0

    def single_use_supervisor():
        nonlocal single_resolutions
        single_resolutions += 1
        return _LiveSupervisor() if single_resolutions == 1 else None

    single = TailnetService(home=tmp_path, get_supervisor=single_use_supervisor)
    outcome = single.leave(
        root_target,
        "local",
        LocalReferences(),
        Op(operation_id="op-single-resolution"),
    )
    assert single_resolutions == 1
    assert outcome.tailnet_forgotten is True
    assert outcome.absent is False
    assert calls == ["tailnet-forget"]


@pytest.mark.parametrize(
    ("scope", "other_tailnets"),
    [
        (Scope(local_scope_id="space-root"), ("space-root",)),
        (
            Scope(
                local_scope_id="space-dept",
                tailnet_id="space-root",
                owns_network=False,
                parent_scope_id="space-root",
            ),
            (),
        ),
        (
            Scope(
                local_scope_id="space-team",
                tailnet_id="space-root",
                owns_network=False,
                parent_scope_id="space-dept",
            ),
            ("space-root",),
        ),
    ],
)
def test_leave_shared_root_and_inherited_scope_produce_no_rpc_or_cleanup(
    tmp_path: Path,
    scope: Scope,
    other_tailnets: tuple[str, ...],
) -> None:
    saved = _seed_receipt(tmp_path, "space-root")
    service = TailnetService(
        home=tmp_path,
        rpc=lambda _op, _params: pytest.fail("no-op leave must not call sidecar"),
    )
    target = service.bind(scope)

    receipt = service.leave(
        target,
        "local",
        LocalReferences(other_tailnet_ids=other_tailnets),
        Op(operation_id="op-noop"),
    )

    assert receipt == LeaveReceipt(
        target=target,
        operation_id="op-noop",
        reason="local",
        tailnet_unchanged=True,
        tailnet_forgotten=False,
        absent=False,
        cleared_local_state=False,
        result=None,
    )
    assert saved.exists()


def test_authority_pin_and_clear_local_redemption_respect_local_references(
    tmp_path: Path,
) -> None:
    service = TailnetService(home=tmp_path)
    root = service.bind(Scope(local_scope_id="space-root"))
    sub = service.bind(
        Scope(
            local_scope_id="space-dept",
            tailnet_id="space-root",
            owns_network=False,
            parent_scope_id="space-root",
        )
    )
    other = service.bind(Scope(local_scope_id="space-other"))

    assert service.authority_pin(root) is None
    pin_authority(tmp_path, "space-root", {"deviceId": "node-auth"})
    pin_authority(tmp_path, other.tailnet_id, {"deviceId": "node-other-auth"})
    assert service.authority_pin(root) == "node-auth"
    assert service.authority_pin(sub) == "node-auth"
    assert service.authority_pin(other) == "node-other-auth"

    saved = _seed_receipt(tmp_path, "space-root")
    record_degraded_redemption(
        tmp_path,
        tailnet_id="space-root",
        invite_id="inv-1",
        code="AUTHORITY_UNREACHABLE",
        error="offline",
    )
    assert (
        service.clear_local_redemption(
            root, LocalReferences(other_tailnet_ids=("space-root",))
        )
        is False
    )
    assert saved.exists()
    assert degraded_redemption_path(tmp_path).exists()

    assert service.clear_local_redemption(sub, LocalReferences()) is True
    assert not saved.exists()
    assert not degraded_redemption_path(tmp_path).exists()


def test_leave_neutral_owning_scope_routes_through_unified_port(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        calls.append((op, dict(params)))
        return {"tailnetId": params["tailnetId"], "forgotten": True}

    service = TailnetService(home=tmp_path, rpc=rpc)
    target = service.bind(Scope(local_scope_id="space-neutral"))
    assert target.owns_network is True
    assert target.tailnet_id == "space-neutral"

    shared = service.leave(
        target,
        "local",
        LocalReferences(other_tailnet_ids=("space-neutral",)),
        Op(operation_id="op-neutral-shared"),
    )
    assert shared.tailnet_unchanged is True
    assert shared.tailnet_forgotten is False
    assert shared.cleared_local_state is False
    assert calls == []

    saved = _seed_receipt(tmp_path, "space-neutral")
    exclusive = service.leave(
        target,
        "local",
        LocalReferences(),
        Op(operation_id="op-neutral-local"),
    )
    assert exclusive == LeaveReceipt(
        target=target,
        operation_id="op-neutral-local",
        reason="local",
        tailnet_unchanged=False,
        tailnet_forgotten=True,
        absent=False,
        cleared_local_state=True,
        result={"tailnetId": "space-neutral", "forgotten": True},
    )
    assert calls == [
        (
            "tailnet-forget",
            {
                "operationId": "op-neutral-local",
                "tailnetId": "space-neutral",
                "left": True,
            },
        )
    ]
    assert not saved.exists()


def _make_pair(tmp_path: Path):
    owner = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a",
        device_uid=ALICE_DEVICE_UID,
    )
    runtime = OrgFsRuntime(
        tmp_path / "home-node-b" / "state",
        node_id="node-b",
        author=f"user:{BOB_OWNER}",
    actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    bob = _OrgApp(
        tmp_path,
        owner=BOB_OWNER,
        user_id=BOB_UID,
        node_id="node-b",
        device_uid=BOB_DEVICE_UID,
        runtime=runtime,
        sidecar=owner._forwarding_supervisor.for_device(BOB_OWNER, "node-b"),
    )
    return owner, bob, runtime


def test_org_leave_no_duplicate_cleanup_and_last_sub_org_clears_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, bob, runtime = _make_pair(tmp_path)
    try:
        root_created = ipc_org_create(owner, create_params(org_key("root")))
        root_space = root_created["spaceId"]
        root_inv = ipc_org_invite(owner, {"org": org_key("root")})
        link_replicas(owner, bob)
        ipc_org_join(bob, {"link": root_inv["link"]})

        clear_calls: list[tuple[str, tuple[str, ...]]] = []
        orig_clear = bob._tailnet_service.clear_local_redemption

        def spy_clear(target: Binding, references: LocalReferences) -> bool:
            clear_calls.append((target.tailnet_id, references.other_tailnet_ids))
            return orig_clear(target, references)

        monkeypatch.setattr(bob._tailnet_service, "clear_local_redemption", spy_clear)
        monkeypatch.setattr(bob, "_detach_zenoh_tailnet", lambda _tid: None, raising=False)

        preview = ipc_org_leave(bob, {"org": org_key("root")})
        done = ipc_org_leave(
            bob,
            {
                "org": org_key("root"),
                "confirmed": True,
                "operationId": preview["operationId"],
                "deviceIds": preview["deviceIds"],
            },
        )
        assert done["phase"] == "complete"
        assert done["tailnetUnchanged"] is False
        assert not receipt_path(bob.mobe_home, root_space).exists()
        assert clear_calls == []
    finally:
        bob.close()
        runtime.close()
        owner.close()

    owner2, bob2, runtime2 = _make_pair(tmp_path / "sub-last")
    try:
        root_created = ipc_org_create(owner2, create_params(org_key("root")))
        root_space = root_created["spaceId"]
        root_inv = ipc_org_invite(owner2, {"org": org_key("root")})
        link_replicas(owner2, bob2)
        ipc_org_join(bob2, {"link": root_inv["link"]})

        ipc_org_create(owner2, create_params(org_key("dept"), org_key("root")))
        dept_inv = ipc_org_invite(owner2, {"org": org_key("dept")})
        ipc_org_join(bob2, {"link": dept_inv["link"]})

        clear_calls2: list[tuple[str, tuple[str, ...]]] = []
        orig_clear2 = bob2._tailnet_service.clear_local_redemption

        def spy_clear2(target: Binding, references: LocalReferences) -> bool:
            clear_calls2.append((target.tailnet_id, references.other_tailnet_ids))
            return orig_clear2(target, references)

        monkeypatch.setattr(bob2._tailnet_service, "clear_local_redemption", spy_clear2)
        monkeypatch.setattr(bob2, "_detach_zenoh_tailnet", lambda _tid: None, raising=False)

        root_preview = ipc_org_leave(bob2, {"org": org_key("root")})
        assert root_preview["tailnetUnchanged"] is True
        root_done = ipc_org_leave(
            bob2,
            {
                "org": org_key("root"),
                "confirmed": True,
                "operationId": root_preview["operationId"],
                "deviceIds": root_preview["deviceIds"],
            },
        )
        assert root_done["tailnetUnchanged"] is True
        assert receipt_path(bob2.mobe_home, root_space).exists()
        assert clear_calls2 == [(root_space, (root_space,))]

        dept_preview = ipc_org_leave(bob2, {"org": org_key("dept")})
        assert dept_preview["tailnetUnchanged"] is True
        dept_done = ipc_org_leave(
            bob2,
            {
                "org": org_key("dept"),
                "confirmed": True,
                "operationId": dept_preview["operationId"],
                "deviceIds": dept_preview["deviceIds"],
            },
        )
        assert dept_done["phase"] == "complete"
        assert dept_done["tailnetUnchanged"] is True
        assert not receipt_path(bob2.mobe_home, root_space).exists()
        assert clear_calls2 == [(root_space, (root_space,)), (root_space, ())]
        assert not any(
            op == "tailnet-forget" for op, _ in bob2._forwarding_supervisor.calls
        )
    finally:
        bob2.close()
        runtime2.close()
        owner2.close()


def test_org_leave_status_read_failure_preserves_authority_refusal_and_runs_forget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, bob, runtime = _make_pair(tmp_path)
    try:
        org = org_key("acme")
        created = ipc_org_create(owner, create_params(org))
        space_id = created["spaceId"]
        invite = ipc_org_invite(owner, {"org": org})
        link_replicas(owner, bob)
        ipc_org_join(bob, {"link": invite["link"]})
        monkeypatch.setattr(bob, "_detach_zenoh_tailnet", lambda _tid: None, raising=False)

        settings_path = bob.mobe_home / "settings.json"
        original_settings = settings_path.read_text("utf-8")
        pinned_self = json.loads(original_settings)
        pinned_self["forwarding"]["tailnet"]["authorities"][space_id]["deviceId"] = "node-b"

        with monkeypatch.context() as outage:
            outage.setitem(
                bob._forwarding_supervisor.failures,
                "membership-status",
                "MEMBERSHIP_SIDECAR_TIMEOUT",
            )
            settings_path.write_text(json.dumps(pinned_self), encoding="utf-8")
            try:
                with pytest.raises(DaemonRequestError) as refused:
                    ipc_org_leave(bob, {"org": org})
                assert refused.value.code == "LAST_AUTHORITY_REFUSED"
            finally:
                settings_path.write_text(original_settings, encoding="utf-8")

            preview = ipc_org_leave(bob, {"org": org})
            assert preview["phase"] == "pending-confirmation"
            assert preview["tailnetUnchanged"] is False
            done = ipc_org_leave(
                bob,
                {
                    "org": org,
                    "confirmed": True,
                    "operationId": preview["operationId"],
                    "deviceIds": preview["deviceIds"],
                },
            )
            assert done["phase"] == "complete"
            assert any(
                op == "tailnet-forget"
                and params == {
                    "operationId": preview["operationId"],
                    "tailnetId": space_id,
                    "left": True,
                }
                for op, params in bob._forwarding_supervisor.calls
            )
    finally:
        bob.close()
        runtime.close()
        owner.close()


def test_org_tailnet_detach_helper_is_retired_and_forwarding_delegates_to_tailnet(
    tmp_path: Path,
) -> None:
    assert not hasattr(TailnetLifecycle, "_detach_tailnet")

    owner = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a",
        device_uid=ALICE_DEVICE_UID,
    )
    try:
        pin_authority(owner.mobe_home, "space-root", {"deviceId": "node-auth"})
        assert owner._org_leave_authority_pin("space-root") == "node-auth"
        saved = _seed_receipt(owner.mobe_home, "space-root")
        owner._org_leave_clear_redemption("space-root")
        assert not saved.exists()
    finally:
        owner.close()
