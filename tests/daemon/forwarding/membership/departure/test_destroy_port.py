# Decision record (tailnet-module-unification slice 4, 2026-12-13):
# - Fail-first internal and public-entry tests for TailnetDestroyPort,
#   TailnetAdmissionPort (fetch_admission_description), refresh_org_admission
#   cutover, org.delete / depart_deleted_org local-reference fence and
#   best-effort cleanup, and retirement of raw org RPC helpers and deprecated
#   create_bound_invite / validate_bound_invite_params wrappers.
"""Focused tests for slice 4 destroy port, admission fetch, and RPC retirement."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
import inspect
import json
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.application.netendpoints.org_admission import refresh_org_admission
from mobe.core.domain.cells.kinds.org.network.create import write_default_acl_policy
from mobe.core.domain.cells.kinds.org.network.directory import InvalidDeviceQuarantine
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkService
from mobe.core.domain.cells.kinds.org.network.state import read_left_orgs
from mobe.core.domain.cells.kinds.org.network.tailnet import TailnetLifecycle
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.edge.services.forwarding.authority import ForwardingControllerAuthority
from mobe.core.edge.services.forwarding.mailbox import (
    ForwardingMailboxMixin,
    MailboxWireMixin,
    SidecarMailboxAdapter,
)
import mobe.core.edge.services.forwarding.mailbox as forwarding_mailbox
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.edge.services.forwarding.supervisor import ForwardingSidecarSupervisor
from mobe.core.edge.services.tailnet import TailnetService
from mobe.core.runtime.ports import (
    DeleteConfirmation,
    DestroyPhase,
    DestroyReceipt,
    Op,
    RootSpace,
    SubSpace,
    TailnetAdmissionPort,
    TailnetDestroyPort,
    TailnetError,
    TailnetPort,
    UserCell,
)
import mobe.core.runtime.ports.interface as ports_interface
import mobe.core.runtime.ports.tailnet as ports_tailnet
from mobe.kernel import subject_cell_id

from tests.support.tailnet_membership import (
    FakeMembershipSidecar,
    make_tailnet_service,
    member,
)


def _nodekey(tag: str) -> str:
    return "nodekey:" + (tag.encode().hex() * 64)[:64]


def test_destroy_and_admission_ports_exported_and_frozen() -> None:
    assert ports_interface.DeleteConfirmation is DeleteConfirmation
    assert ports_interface.DestroyPhase == DestroyPhase
    assert ports_interface.DestroyReceipt is DestroyReceipt
    assert ports_interface.TailnetDestroyPort is TailnetDestroyPort
    assert ports_interface.TailnetAdmissionPort is TailnetAdmissionPort
    assert ports_tailnet.DeleteConfirmation is DeleteConfirmation
    assert ports_tailnet.DestroyReceipt is DestroyReceipt
    assert ports_tailnet.TailnetDestroyPort is TailnetDestroyPort
    assert ports_tailnet.TailnetAdmissionPort is TailnetAdmissionPort
    assert TailnetDestroyPort in TailnetPort.__mro__
    assert TailnetAdmissionPort in TailnetPort.__mro__

    confirmation = DeleteConfirmation(
        expected_revision=3,
        authority_device_id="node-a",
        device_ids=("node-b",),
    )
    with pytest.raises(FrozenInstanceError):
        confirmation.confirmed = False

    binding = TailnetService(home=Path("/tmp")).bind(RootSpace("space-1"))
    receipt = DestroyReceipt(
        target=binding,
        operation_id="op-1",
        tailnet_phase="shutdown",
        tailnet_closed=True,
        result={"closed": True, "nested": {"k": "v"}},
    )
    assert isinstance(receipt.result, MappingProxyType)
    assert isinstance(receipt.result["nested"], MappingProxyType)
    assert receipt.tailnet_forgotten is False
    with pytest.raises(FrozenInstanceError):
        receipt.tailnet_closed = False


def test_root_destroy_sends_exact_shutdown_and_retains_closed_roster(
    tmp_path: Path,
) -> None:
    sidecar = FakeMembershipSidecar(owner="alice", device_id="node-a")
    sidecar.seed("space-root", members=[sidecar.local, member("bob", "node-b")])
    calls: list[tuple[str, dict[str, Any], float | None]] = []

    def rpc(op: str, params: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        calls.append((op, dict(params), timeout))
        return sidecar.membership_request(op, params)

    service = TailnetService(home=tmp_path, rpc=rpc)
    target = service.bind(RootSpace("space-root"))
    confirmation = DeleteConfirmation(
        expected_revision=1,
        authority_device_id="node-a",
        device_ids=("node-b",),
        reason="org-delete",
        confirmed=True,
    )

    receipt = service.destroy(target, confirmation, Op(operation_id="op-del-1", deadline=4.5))

    assert receipt.target == target
    assert receipt.operation_id == "op-del-1"
    assert receipt.tailnet_phase == "shutdown"
    assert receipt.tailnet_closed is True
    assert receipt.tailnet_forgotten is False
    assert receipt.result is not None
    assert receipt.result["closed"] is True
    assert calls == [
        (
            "tailnet-shutdown",
            {
                "operationId": "op-del-1",
                "tailnetId": "space-root",
                "expectedRevision": 1,
                "confirmed": True,
                "reason": "org-delete",
            },
            4.5,
        )
    ]
    assert "space-root" in sidecar.tailnets
    assert sidecar.tailnets["space-root"]["closed"] is True


def test_root_destroy_absent_unconfirmed_and_sidecar_refusals(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def fail_rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        calls.append((op, dict(params)))
        raise AssertionError("unexpected sidecar RPC")

    service = TailnetService(home=tmp_path, rpc=fail_rpc)
    target = service.bind(RootSpace("space-root"))

    absent = service.destroy(target, None, Op(operation_id="op-absent"))
    assert absent.tailnet_phase == "absent"
    assert absent.tailnet_closed is False
    assert absent.tailnet_forgotten is False
    assert absent.result is None
    assert calls == []

    unconfirmed = DeleteConfirmation(
        expected_revision=1,
        authority_device_id="node-a",
        device_ids=(),
        confirmed=False,
    )
    with pytest.raises(TailnetError) as refused:
        service.destroy(target, unconfirmed, Op(operation_id="op-unconfirmed"))
    assert refused.value.code == "CONFIRMATION_REQUIRED"
    assert calls == []

    for code in ("REVISION_CONFLICT", "AUTHORITY_REQUIRED"):
        def raising_rpc(_op: str, _params: dict[str, Any], *, err: str = code) -> dict[str, Any]:
            raise ForwardingSidecarError(f"boom {err}", code=err)

        failing = TailnetService(home=tmp_path, rpc=raising_rpc)
        with pytest.raises(TailnetError) as raised:
            failing.destroy(
                target,
                DeleteConfirmation(
                    expected_revision=1,
                    authority_device_id="node-a",
                    device_ids=(),
                    confirmed=True,
                ),
                Op(operation_id=f"op-{code}"),
            )
        assert raised.value.code == code


def test_subspace_and_personal_destroy_refuse_destructive_commands(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def fail_rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        calls.append((op, dict(params)))
        raise AssertionError("destructive command must never reach sidecar")

    service = TailnetService(home=tmp_path, rpc=fail_rpc)
    confirmation = DeleteConfirmation(
        expected_revision=1,
        authority_device_id="node-a",
        device_ids=("node-b",),
        confirmed=True,
    )

    sub_target = service.bind(SubSpace(space_id="space-child", root_space_id="space-root"))
    sub_receipt = service.destroy(sub_target, confirmation, Op(operation_id="op-sub"))
    assert sub_receipt.tailnet_phase == "inherited"
    assert sub_receipt.tailnet_closed is False
    assert sub_receipt.tailnet_forgotten is False
    assert sub_receipt.result is None
    assert calls == []

    personal_target = service.bind(UserCell(uid="alice-uid"))
    assert personal_target.tailnet_id == subject_cell_id("user", "u.alice-uid")
    with pytest.raises(TailnetError) as personal_err:
        service.destroy(personal_target, confirmation, Op(operation_id="op-personal"))
    assert personal_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"
    assert calls == []


def test_fetch_admission_description_and_refresh_checks(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, Any], float | None]] = []
    authority_key = _nodekey("auth")
    member_key = _nodekey("mem")
    status_row = {
        "tailnetId": "space-root",
        "role": "member",
        "revision": 2,
        "authorityDeviceId": "node-auth",
        "memberReady": True,
        "closed": False,
        "members": [
            {
                "owner": "alice",
                "deviceId": "node-auth",
                "masterPublic": authority_key,
                "serverPublic": authority_key,
                "address": "tcp://127.0.0.1:7447#a",
                "state": "active",
            },
            {
                "owner": "bob",
                "deviceId": "node-bob",
                "masterPublic": member_key,
                "serverPublic": member_key,
                "address": "tcp://127.0.0.1:7448#b",
                "state": "active",
            },
        ],
    }
    fetch_reply: dict[str, Any] = {
        "tailnetId": "space-root",
        "spaceId": "space-root",
        "authorityDeviceId": "node-auth",
        "description": {"version": 2, "spaceId": "space-root"},
    }
    fetch_error: Exception | None = None

    def rpc(op: str, params: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        calls.append((op, dict(params), timeout))
        if op == "org-admission-fetch":
            if fetch_error is not None:
                raise fetch_error
            return dict(fetch_reply)
        if op == "membership-status":
            return {"readiness": {"sidecar": True, "control": True, "member": True}, "tailnets": [status_row]}
        raise AssertionError(f"unexpected op {op}")

    tailnet = TailnetService(home=tmp_path, rpc=rpc)
    target = tailnet.bind(RootSpace("space-root"))
    direct = tailnet.fetch_admission_description(target, "space-root", deadline=3.0)
    assert direct["authorityDeviceId"] == "node-auth"
    assert calls[-1] == (
        "org-admission-fetch",
        {"tailnetId": "space-root", "spaceId": "space-root"},
        3.0,
    )

    received: list[tuple[str, bytes, int | None]] = []
    space = SimpleNamespace(space_id="space-root", name="group-acme", owner="user:alice")
    fs = SimpleNamespace(
        spaces=lambda: [space],
        space_meta=lambda _sid: {"name": "group-acme", "owner": "user:alice"},
        read_text=lambda _sid, _path: (json.dumps({"state": "active"}), 1),
        read_admission_snapshot=lambda _sid: SimpleNamespace(version=1),
    )

    def receive(space_id: str, raw: bytes, *, expected_version: int | None):
        received.append((space_id, raw, expected_version))
        return SimpleNamespace(space_id=space_id, version=2)

    runtime = SimpleNamespace(facade=fs, receive_admission_description=receive)

    class _TrapSupervisor:
        def membership_request(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            raise AssertionError("refresh_org_admission must not call supervisor.membership_request directly")

    app = SimpleNamespace(
        _require_orgfs_runtime=lambda: runtime,
        _start_forwarding_supervisor=lambda: None,
        _forwarding_supervisor=_TrapSupervisor(),
        _tailnet_service=tailnet,
    )
    snapshot = refresh_org_admission(app, "space-root", "space-root")
    assert snapshot.version == 2
    assert received == [
        ("space-root", b'{"version":2,"spaceId":"space-root"}', 1),
    ]

    fetch_reply["authorityDeviceId"] = "node-impostor"
    with pytest.raises(OrgFsError) as mismatch:
        refresh_org_admission(app, "space-root", "space-root")
    assert mismatch.value.code == "not-owner"

    fetch_reply["authorityDeviceId"] = "node-auth"
    fetch_error = ForwardingSidecarError("denied by authority", code="UNAUTHORIZED")
    with pytest.raises(TailnetError) as denied:
        refresh_org_admission(app, "space-root", "space-root")
    assert denied.value.code == "UNAUTHORIZED"

    fetch_error = None
    unavail_app = SimpleNamespace(
        _require_orgfs_runtime=lambda: runtime,
        _start_forwarding_supervisor=lambda: None,
        _forwarding_supervisor=None,
        _tailnet_service=TailnetService(home=tmp_path, get_supervisor=lambda: None),
    )
    with pytest.raises(OrgFsError) as unavail:
        refresh_org_admission(unavail_app, "space-root", "space-root")
    assert unavail.value.code == "unavailable"


def test_depart_deleted_org_respects_local_references_and_best_effort_cleanup(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    runtime = OrgFsRuntime(tmp_path / "state", node_id="node-member", author="user:bob")
    try:
        sidecar = FakeMembershipSidecar(owner="alice", device_id="node-auth")
        calls: list[tuple[str, dict[str, Any]]] = []
        fail_forget = False

        def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
            calls.append((op, dict(params)))
            if op == "tailnet-forget" and fail_forget:
                raise ForwardingSidecarError("transient forget timeout", code="MEMBERSHIP_SIDECAR_TIMEOUT")
            return sidecar.membership_request(op, params)

        logs: list[tuple[str, str, dict[str, Any]]] = []
        service = OrgNetworkService(
            fs=runtime.facade,
            home=home,
            node_id="node-member",
            owner="bob",
            invalid_devices=InvalidDeviceQuarantine(),
            read_own_address=lambda: "tcp://127.0.0.1:7448#bob",
            tailnet=make_tailnet_service(home, rpc=rpc),
            logger=lambda level, _domain, event, **fields: logs.append((level, event, fields)),
            now=lambda: datetime(2026, 12, 13, 20, 0, 0, tzinfo=UTC),
        )
        def _make_org(org_name: str, meta: dict[str, Any]) -> str:
            directory = runtime.facade.create_space(org_name)
            acl = runtime.facade.create_space(f"{org_name}-acl")
            runtime.facade.update_space_meta(directory.space_id, {"aclSpaceId": acl.space_id})
            write_default_acl_policy(runtime.facade, acl.space_id)
            service._store.put_org_meta(org_name, meta)
            return directory.space_id

        root_space_id = _make_org("group-root", {"state": "deleted"})
        _make_org(
            "group-sub",
            {
                "state": "active",
                "parent": "group-root",
                "parentSpaceId": root_space_id,
                "tailnetId": root_space_id,
            },
        )

        sidecar.seed(root_space_id, members=[sidecar.local, member("bob", "node-member")])
        sidecar.tailnets[root_space_id]["role"] = "member"
        sidecar.tailnets[root_space_id]["closed"] = True

        shared_result = service.leave("group-root")
        assert shared_result["phase"] == "complete"
        assert shared_result["reason"] == "org-deleted"
        assert "group-root" in read_left_orgs(home)
        assert not any(op == "tailnet-forget" for op, _ in calls)
        assert root_space_id in sidecar.tailnets

        service._store.put_org_meta(
            "group-sub",
            {
                "state": "deleted",
                "parent": "group-root",
                "parentSpaceId": root_space_id,
                "tailnetId": root_space_id,
            },
        )
        sub_result = service.leave("group-sub")
        assert sub_result["phase"] == "complete"
        assert sub_result["reason"] == "org-deleted"
        assert not any(op == "tailnet-forget" for op, _ in calls)

        solo_space_id = _make_org("group-solo", {"state": "deleted"})
        sidecar.seed(solo_space_id, members=[sidecar.local, member("bob", "node-member")])
        sidecar.tailnets[solo_space_id]["role"] = "member"
        sidecar.tailnets[solo_space_id]["closed"] = True

        fail_forget = True
        degraded = service.leave("group-solo")
        assert degraded["phase"] == "complete"
        assert degraded["reason"] == "org-deleted"
        assert any(
            event == "org.leave.forget-failed" and fields.get("code") == "MEMBERSHIP_SIDECAR_TIMEOUT"
            for _lvl, event, fields in logs
        )
        forget_calls = [params for op, params in calls if op == "tailnet-forget"]
        assert len(forget_calls) == 1
        assert forget_calls[0]["tailnetId"] == solo_space_id
        assert forget_calls[0]["orgDeleted"] is True
    finally:
        runtime.close()


def test_depart_deleted_org_unreadable_sibling_stays_best_effort_and_skips_forget(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    runtime = OrgFsRuntime(tmp_path / "state", node_id="node-member", author="user:bob")
    try:
        sidecar = FakeMembershipSidecar(owner="alice", device_id="node-auth")
        calls: list[tuple[str, dict[str, Any]]] = []

        def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
            calls.append((op, dict(params)))
            return sidecar.membership_request(op, params)

        logs: list[tuple[str, str, dict[str, Any]]] = []
        service = OrgNetworkService(
            fs=runtime.facade,
            home=home,
            node_id="node-member",
            owner="bob",
            invalid_devices=InvalidDeviceQuarantine(),
            read_own_address=lambda: "tcp://127.0.0.1:7448#bob",
            tailnet=make_tailnet_service(home, rpc=rpc),
            logger=lambda level, _domain, event, **fields: logs.append((level, event, fields)),
            now=lambda: datetime(2026, 12, 13, 20, 30, 0, tzinfo=UTC),
        )

        directory = runtime.facade.create_space("group-root")
        acl = runtime.facade.create_space("group-root-acl")
        runtime.facade.update_space_meta(directory.space_id, {"aclSpaceId": acl.space_id})
        write_default_acl_policy(runtime.facade, acl.space_id)
        service._store.put_org_meta("group-root", {"state": "deleted"})

        sidecar.seed(directory.space_id, members=[sidecar.local, member("bob", "node-member")])
        sidecar.tailnets[directory.space_id]["role"] = "authority"
        sidecar.tailnets[directory.space_id]["closed"] = False
        with pytest.raises(Exception) as auth_refused:
            service.leave("group-root")
        assert getattr(auth_refused.value, "code", None) == "LAST_AUTHORITY_REFUSED"
        assert "group-root" not in read_left_orgs(home)

        sidecar.tailnets[directory.space_id]["role"] = "member"
        sidecar.tailnets[directory.space_id]["closed"] = True

        original_orgs = service._orgs
        original_require_space = service._require_space
        service._orgs = lambda: [*original_orgs(), "group-partial-unreadable"]

        def _require_space_with_partial(name: str):
            if name == "group-partial-unreadable":
                raise OrgFsError("unknown-space", {"org": name})
            return original_require_space(name)

        service._require_space = _require_space_with_partial

        result = service.leave("group-root")

        assert result == {
            "org": "group-root",
            "spaceId": directory.space_id,
            "phase": "complete",
            "reason": "org-deleted",
        }
        assert "group-root" in read_left_orgs(home)
        assert not any(op == "tailnet-forget" for op, _ in calls)
        assert directory.space_id in sidecar.tailnets
        assert any(
            event == "org.leave.forget-failed"
            and fields.get("org") == "group-root"
            and fields.get("code") == "unknown-space"
            for _lvl, event, fields in logs
        )
    finally:
        runtime.close()


def test_raw_org_rpc_and_bound_invite_wrappers_are_retired() -> None:
    assert not hasattr(TailnetLifecycle, "_tailnet_call")
    assert not hasattr(TailnetLifecycle, "_tailnet_raw_call")
    assert "membership_request" not in inspect.signature(OrgNetworkService.__init__).parameters
    assert not hasattr(ForwardingControllerAuthority, "create_bound_invite")
    assert not hasattr(ForwardingSidecarSupervisor, "create_bound_invite")
    assert not hasattr(ForwardingMailboxMixin, "create_bound_invite")
    assert not hasattr(MailboxWireMixin, "create_bound_invite")
    assert "create_bound_invite" not in SidecarMailboxAdapter.__dataclass_fields__
    assert not hasattr(forwarding_mailbox, "validate_bound_invite_params")
