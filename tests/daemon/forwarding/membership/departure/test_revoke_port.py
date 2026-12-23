# Decision record (tailnet-module-unification slice 3, 2026-12-13):
# - Fail-first unit and durable-intent tests for TailnetRevokePort,
#   ConfirmedDevices, RevokeRequest, RevokePlan, and RevokeReceipt.
# - Covers callback-free four-stage flow (prepare_revoke -> OrgFS write ->
#   commit_revoke -> mark_revoke_projected), non-owning scope zero-RPC refusal,
#   REVISION_CONFLICT proof and non-expanding reconfirmation, replacement
#   incarnation MEMBER_CONFLICT, document_confirmed self-leave sweep and
#   pending_self_leaves resume (KP-374), forget_removals housekeeping,
#   pre-slice-3 durable journal continuity, neutral Scope routing, and
#   retirement of forwarding.membership.removal / ForwardingOrgLeaveMixin.
"""Focused tests for unified tailnet revoke port and durable journal continuity."""

from __future__ import annotations

import copy
from dataclasses import FrozenInstanceError, replace
import hashlib
import importlib
import json
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.edge.services.forwarding.supervisor import ForwardingSidecarSupervisor
from mobe.core.edge.services.tailnet import RemovalJournal, TailnetService
from mobe.core.runtime.ports import (
    ConfirmedDevices,
    Op,
    RevokePlan,
    RevokeReceipt,
    RevokeRequest,
    Scope,
    TailnetError,
    TailnetPort,
    TailnetRevokePort,
)


def _member_row(owner: str, device_id: str, *, state: str = "active") -> dict[str, Any]:
    return {
        "owner": owner,
        "deviceId": device_id,
        "state": state,
        "masterPublic": f"master-{device_id}",
        "serverPublic": f"server-{device_id}",
        "address": "100.64.0.1:41641",
    }


def _identity_digest(row: dict[str, Any]) -> str:
    values = [row["owner"], row["masterPublic"], row["serverPublic"]]
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def _key_digests(row: dict[str, Any]) -> list[str]:
    return sorted(
        {
            hashlib.sha256(row["masterPublic"].encode()).hexdigest(),
            hashlib.sha256(row["serverPublic"].encode()).hexdigest(),
        }
    )


def _journal_path(
    home: Path, tailnet_id: str, owner: str, only_device: str | None = None
) -> Path:
    key = hashlib.sha256(json.dumps([tailnet_id, owner, only_device]).encode()).hexdigest()
    return home / "tailnet" / "removals" / f"{key}.json"


def test_runtime_ports_exports_revoke_contracts() -> None:
    import mobe.core.runtime.ports as ports

    for name in (
        "ConfirmedDevices",
        "RevokeRequest",
        "RevokePlan",
        "RevokeReceipt",
        "TailnetRevokePort",
        "TailnetPort",
    ):
        assert hasattr(ports, name)
        assert name in ports.__all__
    assert TailnetRevokePort in TailnetPort.__mro__
    assert hasattr(TailnetService, "revoke_devices")
    assert hasattr(ports, "RemovalJournalPort")
    for method in (
        "prepare_revoke",
        "commit_revoke",
        "mark_revoke_projected",
        "pending_self_leaves",
        "forget_removals",
    ):
        assert hasattr(RemovalJournal, method) and hasattr(ports.RemovalJournalPort, method)

    confirmed = ConfirmedDevices(
        device_ids=("b1",),
        expected_revision=2,
        authority_device_id="local",
        target_identity_digests={"b1": "digest-b1"},
        target_key_digests=("key-1",),
    )
    assert isinstance(confirmed.target_identity_digests, MappingProxyType)
    with pytest.raises(FrozenInstanceError):
        confirmed.expected_revision = 3  # type: ignore[misc]
    with pytest.raises(TypeError):
        confirmed.target_identity_digests["b1"] = "other"  # type: ignore[index]

    req = RevokeRequest(owner="bob", selected_device_ids=("b1",))
    with pytest.raises(FrozenInstanceError):
        req.owner = "alice"  # type: ignore[misc]


def test_revoke_four_stage_flow_and_projection_recovery_without_upper_callbacks(
    tmp_path: Path,
) -> None:
    table: dict[str, Any] = {
        "tailnetId": "space-root",
        "revision": 2,
        "role": "authority",
        "authorityDeviceId": "local",
        "members": [_member_row("bob", "b1"), _member_row("bob", "b2")],
    }
    revokes: list[dict[str, Any]] = []

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        if op == "membership-status":
            return {"tailnets": [copy.deepcopy(table)]}
        assert op == "member-revoke"
        revokes.append(copy.deepcopy(params))
        for row in table["members"]:
            if row["deviceId"] in params["deviceIds"]:
                row["state"] = "tombstone"
        table["revision"] += 1
        return {"revision": table["revision"], "propagation": "lease-bounded"}

    service = TailnetService(home=tmp_path, rpc=rpc)
    target = service.bind(Scope(local_scope_id="space-root"))
    seat = {"space-root": {"user:bob": "t1"}, "space-root-acl": {"user:bob": "t1"}}

    log = RemovalJournal(service.home, service)
    preview = log.prepare_revoke(
        target,
        RevokeRequest(owner="bob", selected_device_ids=("b1",)),
        confirmed=False,
        operation_id=None,
        device_ids=None,
        seat_snapshot=seat,
        local_device="local",
        operator="owner",
    )
    assert isinstance(preview, RevokePlan)
    assert preview.phase == "pending-confirmation"
    assert preview.device_ids == ("b1",)
    assert preview.selected_device_ids == ("b1",)
    assert preview.remaining_device_ids == ("b2",)
    assert preview.membership_action == "preserved"
    assert preview.needs_upper_write is False
    assert preview.pending_projection is False
    assert revokes == []

    prepared = log.prepare_revoke(
        target,
        RevokeRequest(owner="bob"),
        confirmed=True,
        operation_id=preview.operation_id,
        device_ids=preview.device_ids,
        seat_snapshot=seat,
        local_device="local",
        operator="owner",
    )
    assert prepared.phase == "orgfs-pending"
    assert prepared.confirmed is True
    assert prepared.needs_upper_write is False
    assert revokes == []

    committed = log.commit_revoke(
        target,
        prepared,
        upper_receipt="preserved",
        local_device="local",
        operator="owner",
        seat_snapshot=seat,
    )
    assert isinstance(committed, RevokeReceipt)
    assert committed.phase == "complete"
    assert committed.pending_projection is True
    assert committed.tailnet_unchanged is False
    assert committed.result == {"revision": 3, "propagation": "lease-bounded"}
    assert len(revokes) == 1
    assert revokes[0]["deviceIds"] == ["b1"]
    assert revokes[0]["operationId"] == preview.operation_id

    recovered = log.prepare_revoke(
        target,
        RevokeRequest(owner="bob", selected_device_ids=("b1",)),
        confirmed=False,
        operation_id=None,
        device_ids=None,
        seat_snapshot=seat,
        local_device="local",
        operator="owner",
    )
    assert recovered.phase == "complete"
    assert recovered.pending_projection is True
    assert recovered.operation_id == preview.operation_id

    projected = log.mark_revoke_projected(
        target,
        committed,
        seat_snapshot=seat,
        local_device="local",
        operator="owner",
    )
    assert projected.phase == "complete"
    assert projected.pending_projection is False
    assert len(revokes) == 1

    full_preview = log.prepare_revoke(
        target,
        RevokeRequest(owner="bob"),
        confirmed=False,
        operation_id=None,
        device_ids=None,
        seat_snapshot=seat,
        local_device="local",
        operator="owner",
    )
    assert full_preview.phase == "pending-confirmation"
    assert full_preview.device_ids == ("b2",)
    full_prepared = log.prepare_revoke(
        target,
        RevokeRequest(owner="bob"),
        confirmed=True,
        operation_id=full_preview.operation_id,
        device_ids=full_preview.device_ids,
        seat_snapshot=seat,
        local_device="local",
        operator="owner",
    )
    assert full_prepared.phase == "orgfs-pending"
    assert full_prepared.needs_upper_write is True
    full_done = log.commit_revoke(
        target,
        full_prepared,
        upper_receipt="committed",
        local_device="local",
        operator="owner",
    )
    assert full_done.phase == "complete"
    assert full_done.pending_projection is False
    assert full_done.to_public_dict()["upperLayerReceipt"] == "committed"
    assert len(revokes) == 2
    assert revokes[1]["deviceIds"] == ["b2"]


def test_revoke_subspace_never_calls_sidecar_and_returns_tailnet_unchanged(
    tmp_path: Path,
) -> None:
    service = TailnetService(
        home=tmp_path,
        rpc=lambda _op, _params: pytest.fail("inherited scope revoke must never call sidecar"),
    )
    sub = service.bind(
        Scope(
            local_scope_id="space-dept",
            tailnet_id="space-root",
            owns_network=False,
            parent_scope_id="space-root",
        )
    )

    direct = service.revoke_devices(
        sub,
        ConfirmedDevices(
            device_ids=("b1",),
            expected_revision=1,
            authority_device_id="local",
            target_identity_digests={"b1": "d1"},
            target_key_digests=("k1",),
        ),
        Op(operation_id="op-sub-direct"),
    )
    assert direct.tailnet_unchanged is True
    assert direct.device_ids == ()
    assert direct.result is None

    log = RemovalJournal(service.home, service)
    planned = log.prepare_revoke(
        sub,
        RevokeRequest(owner="bob"),
        confirmed=True,
        operation_id="op-sub-plan",
        device_ids=(),
        seat_snapshot=None,
        local_device="local",
        operator="owner",
    )
    assert planned.tailnet_unchanged is True
    assert planned.needs_upper_write is False

    committed = log.commit_revoke(
        sub,
        planned,
        upper_receipt="committed",
        local_device="local",
        operator="owner",
    )
    assert committed.tailnet_unchanged is True
    assert log.pending_self_leaves(sub) == ()
    assert log.forget_removals(sub) == 0


def test_revoke_revision_conflict_freezes_proof_non_expanding_and_blocks_replacement(
    tmp_path: Path,
) -> None:
    table: dict[str, Any] = {
        "tailnetId": "space-root",
        "revision": 1,
        "role": "authority",
        "authorityDeviceId": "local",
        "members": [_member_row("bob", "b1"), _member_row("bob", "b2")],
    }
    revokes: list[dict[str, Any]] = []

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        if op in ("membership-status", "roster-fetch"):
            return {"tailnets": [copy.deepcopy(table)]}
        revokes.append(copy.deepcopy(params))
        if params["expectedRevision"] != table["revision"]:
            raise ForwardingSidecarError("stale", code="REVISION_CONFLICT")
        return {"revision": table["revision"] + 1, "propagation": "lease-bounded"}

    service = TailnetService(home=tmp_path, rpc=rpc)
    target = service.bind(Scope(local_scope_id="space-root"))

    log = RemovalJournal(service.home, service)
    preview = log.prepare_revoke(
        target,
        RevokeRequest(owner="bob"),
        confirmed=False,
        operation_id=None,
        device_ids=None,
        seat_snapshot=None,
        local_device="local",
        operator="owner",
    )
    prepared = log.prepare_revoke(
        target,
        RevokeRequest(owner="bob"),
        confirmed=True,
        operation_id=preview.operation_id,
        device_ids=preview.device_ids,
        seat_snapshot=None,
        local_device="local",
        operator="owner",
    )
    table["revision"] = 2
    with pytest.raises(TailnetError) as conflict:
        log.commit_revoke(
            target,
            prepared,
            upper_receipt="committed",
            local_device="local",
            operator="owner",
        )
    assert conflict.value.code == "REVISION_CONFLICT"

    stored = json.loads(_journal_path(tmp_path, "space-root", "bob").read_text("utf-8"))
    assert stored["phase"] == "revision-conflict"
    assert stored["revisionConflictProof"] == "authority-rejected-before-commit"

    table["members"].append(_member_row("bob", "b3-new"))
    refreshed = log.prepare_revoke(
        target,
        RevokeRequest(owner="bob"),
        confirmed=True,
        operation_id=preview.operation_id,
        device_ids=preview.device_ids,
        seat_snapshot=None,
        local_device="local",
        operator="owner",
    )
    assert refreshed.phase == "revision-confirmation"
    assert refreshed.revision_refresh == {
        "oldRevision": 1,
        "newRevision": 2,
        "remainingDeviceIds": ("b1", "b2"),
        "alreadyRemovedDeviceIds": (),
        "unselectedDeviceIds": ("b3-new",),
    }
    assert len(revokes) == 1

    reconfirmed = log.prepare_revoke(
        target,
        RevokeRequest(owner="bob"),
        confirmed=True,
        operation_id=preview.operation_id,
        device_ids=preview.device_ids,
        seat_snapshot=None,
        local_device="local",
        operator="owner",
    )
    assert reconfirmed.phase == "tailnet-pending"
    assert reconfirmed.needs_upper_write is False

    done = log.commit_revoke(
        target,
        reconfirmed,
        upper_receipt="committed",
        local_device="local",
        operator="owner",
    )
    assert done.phase == "complete"
    assert done.operation_id == preview.operation_id
    assert revokes[-1]["deviceIds"] == ["b1", "b2"]
    assert revokes[-1]["expectedRevision"] == 2
    assert done.revision_audit[-1]["unselectedDeviceIds"] == ("b3-new",)

    replacement_home = tmp_path / "replacement"
    table2 = {
        "tailnetId": "space-root",
        "revision": 1,
        "role": "authority",
        "authorityDeviceId": "local",
        "members": [_member_row("bob", "b1")],
    }
    service2 = TailnetService(
        home=replacement_home,
        rpc=lambda op, params: (
            {"tailnets": [copy.deepcopy(table2)]}
            if op in ("membership-status", "roster-fetch")
            else (_ for _ in ()).throw(ForwardingSidecarError("stale", code="REVISION_CONFLICT"))
        ),
    )
    log2 = RemovalJournal(service2.home, service2)
    p2 = log2.prepare_revoke(
        target,
        RevokeRequest(owner="bob"),
        confirmed=False,
        operation_id=None,
        device_ids=None,
        seat_snapshot=None,
        local_device="local",
        operator="owner",
    )
    p2_prepared = log2.prepare_revoke(
        target,
        RevokeRequest(owner="bob"),
        confirmed=True,
        operation_id=p2.operation_id,
        device_ids=p2.device_ids,
        seat_snapshot=None,
        local_device="local",
        operator="owner",
    )
    with pytest.raises(TailnetError):
        log2.commit_revoke(
            target,
            p2_prepared,
            upper_receipt="committed",
            local_device="local",
            operator="owner",
        )
    table2["revision"] = 2
    table2["members"][0]["deviceId"] = "b1-reincarnated"
    with pytest.raises(TailnetError) as replaced:
        log2.prepare_revoke(
            target,
            RevokeRequest(owner="bob"),
            confirmed=False,
            operation_id=None,
            device_ids=None,
            seat_snapshot=None,
            local_device="local",
            operator="owner",
        )
    assert replaced.value.code == "MEMBER_CONFLICT"


def test_revoke_document_confirmed_self_leave_sweep_pending_and_forget(
    tmp_path: Path,
) -> None:
    table: dict[str, Any] = {
        "tailnetId": "space-root",
        "revision": 1,
        "role": "authority",
        "authorityDeviceId": "local",
        "members": [_member_row("bob", "b1")],
    }
    fail_conflict = True
    revokes: list[dict[str, Any]] = []

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        if op == "membership-status":
            return {"tailnets": [copy.deepcopy(table)]}
        revokes.append(copy.deepcopy(params))
        if fail_conflict:
            raise ForwardingSidecarError("stale", code="REVISION_CONFLICT")
        return {"revision": table["revision"] + 1, "propagation": "lease-bounded"}

    service = TailnetService(home=tmp_path, rpc=rpc)
    target = service.bind(Scope(local_scope_id="space-root"))
    other = service.bind(Scope(local_scope_id="space-other"))

    log = RemovalJournal(service.home, service)
    stale_preview = log.prepare_revoke(
        target,
        RevokeRequest(owner="bob"),
        confirmed=False,
        operation_id=None,
        device_ids=None,
        seat_snapshot=None,
        local_device="local",
        operator="owner",
    )
    assert stale_preview.phase == "pending-confirmation"

    plan = log.prepare_revoke(
        target,
        RevokeRequest(owner="bob", reason="self-leave", document_confirmed=True),
        confirmed=True,
        operation_id=None,
        device_ids=None,
        seat_snapshot=None,
        local_device="local",
        operator="owner",
    )
    assert plan.phase == "orgfs-pending"
    assert plan.reason == "self-leave"
    assert plan.operation_id != stale_preview.operation_id
    assert log.pending_self_leaves(target) == ("bob",)

    with pytest.raises(TailnetError) as conflict:
        log.commit_revoke(
            target,
            plan,
            upper_receipt="committed",
            local_device="local",
            operator="owner",
        )
    assert conflict.value.code == "REVISION_CONFLICT"
    assert log.pending_self_leaves(target) == ("bob",)

    fail_conflict = False
    table["revision"] = 2
    table["members"].append(_member_row("bob", "b2-late"))
    resumed_plan = log.prepare_revoke(
        target,
        RevokeRequest(owner="bob", reason="self-leave", document_confirmed=True),
        confirmed=True,
        operation_id=None,
        device_ids=None,
        seat_snapshot=None,
        local_device="local",
        operator="owner",
    )
    assert resumed_plan.phase == "tailnet-pending"
    assert resumed_plan.operation_id == plan.operation_id

    done = log.commit_revoke(
        target,
        resumed_plan,
        upper_receipt="committed",
        local_device="local",
        operator="owner",
    )
    assert done.phase == "complete"
    assert revokes[-1]["deviceIds"] == ["b1"]
    assert revokes[-1]["expectedRevision"] == 2
    assert done.revision_audit[-1]["unselectedDeviceIds"] == ("b2-late",)
    assert log.pending_self_leaves(target) == ()

    other_path = _journal_path(tmp_path, "space-other", "carol")
    other_path.parent.mkdir(parents=True, exist_ok=True)
    other_path.write_text(
        json.dumps({"tailnetId": "space-other", "owner": "carol", "phase": "pending-confirmation"}),
        encoding="utf-8",
    )
    assert log.forget_removals(target) == 1
    assert not _journal_path(tmp_path, "space-root", "bob").exists()
    assert other_path.exists()
    assert log.forget_removals(other) == 1
    assert not other_path.exists()


def test_revoke_reads_and_continues_legacy_durable_intent_files(tmp_path: Path) -> None:
    row = _member_row("bob", "b1")
    table = {
        "tailnetId": "space-root",
        "revision": 4,
        "role": "authority",
        "authorityDeviceId": "local",
        "members": [row],
    }
    revokes: list[dict[str, Any]] = []

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        if op == "membership-status":
            return {"tailnets": [copy.deepcopy(table)]}
        revokes.append(copy.deepcopy(params))
        return {"revision": 5, "propagation": "lease-bounded"}

    legacy_op_id = "legacy-op-0001"
    legacy_path = _journal_path(tmp_path, "space-root", "bob")
    legacy_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_path.write_text(
        json.dumps(
            {
                "operationId": legacy_op_id,
                "tailnetId": "space-root",
                "owner": "bob",
                "deviceIds": ["b1"],
                "expectedRevision": 4,
                "authorityDeviceId": "local",
                "role": "authority",
                "phase": "orgfs-pending",
                "reason": "operator-removal",
                "confirmed": True,
                "targetIdentityDigests": {"b1": _identity_digest(row)},
                "targetKeyDigests": _key_digests(row),
                "_memberSeat": {
                    "space-root": {"user:bob": "t1"},
                    "space-root-acl": {"user:bob": "t1"},
                },
            }
        ),
        encoding="utf-8",
    )

    service = TailnetService(home=tmp_path, rpc=rpc)
    target = service.bind(Scope(local_scope_id="space-root"))
    partial_seat = {"space-root": {}, "space-root-acl": {"user:bob": "t1"}}

    log = RemovalJournal(service.home, service)
    resumed = log.prepare_revoke(
        target,
        RevokeRequest(owner="bob"),
        confirmed=True,
        operation_id=legacy_op_id,
        device_ids=("b1",),
        seat_snapshot=partial_seat,
        local_device="local",
        operator="owner",
    )
    assert resumed.phase == "orgfs-pending"
    assert resumed.operation_id == legacy_op_id
    assert resumed.needs_upper_write is True

    done = log.commit_revoke(
        target,
        resumed,
        upper_receipt="committed",
        local_device="local",
        operator="owner",
        seat_snapshot={"space-root": {}, "space-root-acl": {}},
    )
    assert done.phase == "complete"
    assert done.operation_id == legacy_op_id
    assert revokes == [
        {
            "operationId": legacy_op_id,
            "tailnetId": "space-root",
            "deviceIds": ["b1"],
            "expectedRevision": 4,
            "reason": "operator-removal",
            "confirmed": True,
        }
    ]


def test_revoke_neutral_owning_scope_routes_through_unified_port(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        calls.append((op, dict(params)))
        return {"revision": 2, "propagation": "lease-bounded"}

    service = TailnetService(home=tmp_path, rpc=rpc)
    target = service.bind(Scope(local_scope_id="space-neutral"))
    assert target.owns_network is True
    assert target.tailnet_id == "space-neutral"

    receipt = service.revoke_devices(
        target,
        ConfirmedDevices(
            device_ids=("dev-old",),
            expected_revision=1,
            authority_device_id="dev-local",
            target_identity_digests={"dev-old": "digest-old"},
            target_key_digests=("key-old",),
            reason="operator-removal",
            confirmed=True,
        ),
        Op(operation_id="op-neutral-revoke"),
    )
    assert receipt.tailnet_unchanged is False
    assert receipt.device_ids == ("dev-old",)
    assert calls == [
        (
            "member-revoke",
            {
                "operationId": "op-neutral-revoke",
                "tailnetId": "space-neutral",
                "deviceIds": ["dev-old"],
                "expectedRevision": 1,
                "reason": "operator-removal",
                "confirmed": True,
            },
        )
    ]


def test_legacy_removal_module_and_mixin_are_retired() -> None:
    import mobe.core.edge.services.forwarding.membership as membership
    from mobe.core.edge.services.forwarding.membership.impl import network as impl_network

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("mobe.core.edge.services.forwarding.membership.removal")
    assert not hasattr(membership, "RemovalJournal")
    for retired in ("detach", "revoke", "DetachReceipt", "RevokeReceipt"):
        assert not hasattr(membership, retired)
        assert not hasattr(impl_network, retired)
    assert hasattr(membership, "attach")
    assert hasattr(membership, "AttachReceipt")
    assert hasattr(impl_network, "attach")
    assert hasattr(impl_network, "AttachReceipt")
    assert not hasattr(ForwardingSidecarSupervisor, "org_leave_authority_pin")
    assert not hasattr(ForwardingSidecarSupervisor, "org_leave_clear_redemption")


def test_revoke_commit_and_projection_lock_only_own_journal_and_fence_stale_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    from mobe.core.edge.services.tailnet.lifecycle.departure import journal as journal_mod

    table: dict[str, Any] = {
        "tailnetId": "space-root",
        "revision": 2,
        "role": "authority",
        "authorityDeviceId": "local",
        "members": [_member_row("bob", "b1"), _member_row("carol", "c1")],
    }
    revokes: list[dict[str, Any]] = []

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        if op == "membership-status":
            return {"tailnets": [copy.deepcopy(table)]}
        revokes.append(copy.deepcopy(params))
        for row in table["members"]:
            if row["deviceId"] in params["deviceIds"]:
                row["state"] = "tombstone"
        table["revision"] += 1
        return {"revision": table["revision"], "propagation": "lease-bounded"}

    service = TailnetService(home=tmp_path, rpc=rpc)
    target = service.bind(Scope(local_scope_id="space-root"))
    seat = {"space-root": {"user:bob": "t1"}, "space-root-acl": {"user:bob": "t1"}}

    unrelated_path = _journal_path(tmp_path, "space-root", "carol")
    unrelated_path.parent.mkdir(parents=True, exist_ok=True)
    unrelated_path.write_text(
        json.dumps({"tailnetId": "space-root", "owner": "carol", "operationId": "op-carol", "phase": "orgfs-pending"}),
        encoding="utf-8",
    )
    unrelated_lock = unrelated_path.with_suffix(".lock")

    log = RemovalJournal(service.home, service)
    preview = log.prepare_revoke(
        target,
        RevokeRequest(owner="bob", selected_device_ids=("b1",)),
        confirmed=False,
        operation_id=None,
        device_ids=None,
        seat_snapshot=seat,
        local_device="local",
        operator="owner",
    )
    prepared = log.prepare_revoke(
        target,
        RevokeRequest(owner="bob"),
        confirmed=True,
        operation_id=preview.operation_id,
        device_ids=preview.device_ids,
        seat_snapshot=seat,
        local_device="local",
        operator="owner",
    )
    assert prepared.journal_key
    own_lock = tmp_path / "tailnet" / "removals" / f"{prepared.journal_key}.lock"

    opened_locks: list[Path] = []
    real_open = os.open

    def spy_open(path: Any, flags: int, mode: int = 0o777) -> int:
        p = Path(path)
        if p.suffix == ".lock":
            opened_locks.append(p)
        return real_open(path, flags, mode)

    monkeypatch.setattr(journal_mod.os, "open", spy_open)
    committed = log.commit_revoke(
        target,
        prepared,
        upper_receipt="preserved",
        local_device="local",
        operator="owner",
        seat_snapshot=seat,
    )
    assert committed.phase == "complete"
    assert committed.pending_projection is True
    assert opened_locks == [own_lock]
    assert unrelated_lock not in opened_locks

    for bad_ack in (
        replace(committed, phase="orgfs-pending"),
        replace(committed, confirmed=False),
        replace(committed, expected_revision=999),
        replace(committed, reason="self-leave"),
    ):
        with pytest.raises(TailnetError) as bad_ack_err:
            log.mark_revoke_projected(
                target, bad_ack, seat_snapshot=seat, local_device="local", operator="owner",
            )
        assert bad_ack_err.value.code == "REMOVAL_CONFIRMATION_STALE"

    opened_locks.clear()
    projected = log.mark_revoke_projected(
        target,
        committed,
        seat_snapshot=seat,
        local_device="local",
        operator="owner",
    )
    assert projected.pending_projection is False
    assert opened_locks == [own_lock]
    assert unrelated_lock not in opened_locks
    monkeypatch.undo()

    stale_home = tmp_path / "stale-phase"
    table2: dict[str, Any] = {
        "tailnetId": "space-root",
        "revision": 3,
        "role": "authority",
        "authorityDeviceId": "local",
        "members": [_member_row("bob", "b1")],
    }
    revokes2: list[dict[str, Any]] = []
    service2 = TailnetService(
        home=stale_home,
        rpc=lambda op, params: (
            {"tailnets": [copy.deepcopy(table2)]}
            if op == "membership-status"
            else (revokes2.append(dict(params)) or {"revision": 4})
        ),
    )
    log2 = RemovalJournal(service2.home, service2)
    p2 = log2.prepare_revoke(
        target, RevokeRequest(owner="bob"), confirmed=False, operation_id=None,
        device_ids=None, seat_snapshot=seat, local_device="local", operator="owner",
    )
    prep2 = log2.prepare_revoke(
        target, RevokeRequest(owner="bob"), confirmed=True, operation_id=p2.operation_id,
        device_ids=p2.device_ids, seat_snapshot=seat, local_device="local", operator="owner",
    )
    for bad_key in ("", "../escape", "not-64-hex", "A" * 64):
        with pytest.raises(TailnetError) as missing_key:
            log2.commit_revoke(
                target, replace(prep2, journal_key=bad_key), upper_receipt="committed",
                local_device="local", operator="owner",
            )
        assert missing_key.value.code == "REMOVAL_CONFIRMATION_STALE" and revokes2 == []

    journal_file = stale_home / "tailnet" / "removals" / f"{prep2.journal_key}.json"
    mutated = json.loads(journal_file.read_text("utf-8"))
    for patch in (
        {"phase": "pending-confirmation"},
        {"phase": "orgfs-pending", "deviceIds": ["b1", "b-injected"]},
        {"phase": "orgfs-pending", "deviceIds": ["b1"], "reason": "self-leave"},
        {"phase": "orgfs-pending", "deviceIds": ["b1"], "reason": "operator-removal", "pendingDeviceIds": ["b1", "b2"]},
    ):
        mutated.update(patch)
        journal_file.write_text(json.dumps(mutated), encoding="utf-8")
        with pytest.raises(TailnetError) as stale_err:
            log2.commit_revoke(
                target, prep2, upper_receipt="committed", local_device="local", operator="owner",
            )
        assert stale_err.value.code == "REMOVAL_CONFIRMATION_STALE" and revokes2 == []

    log2.forget_removals(target)
    with pytest.raises(TailnetError) as forgotten:
        log2.commit_revoke(
            target, prep2, upper_receipt="committed", local_device="local", operator="owner",
        )
    assert forgotten.value.code == "REMOVAL_CONFIRMATION_STALE" and revokes2 == []


def test_revoke_missing_seat_fails_closed_for_seat_fenced_and_replay_contracts(
    tmp_path: Path,
) -> None:
    table: dict[str, Any] = {
        "tailnetId": "space-root",
        "revision": 2,
        "role": "authority",
        "authorityDeviceId": "local",
        "members": [_member_row("bob", "b1"), _member_row("bob", "b2")],
    }
    revokes: list[dict[str, Any]] = []

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        if op == "membership-status":
            return {"tailnets": [copy.deepcopy(table)]}
        revokes.append(copy.deepcopy(params))
        for row in table["members"]:
            if row["deviceId"] in params["deviceIds"]:
                row["state"] = "tombstone"
        table["revision"] += 1
        return {"revision": table["revision"], "propagation": "lease-bounded"}

    svc = TailnetService(home=tmp_path, rpc=rpc)
    target = svc.bind(Scope(local_scope_id="space-root"))
    seat = {"space-root": {"user:bob": "t1"}, "space-root-acl": {"user:bob": "t1"}}
    log = RemovalJournal(svc.home, svc)
    preview = log.prepare_revoke(
        target, RevokeRequest(owner="bob", selected_device_ids=("b1",)), confirmed=False,
        operation_id=None, device_ids=None, seat_snapshot=seat, local_device="local",
        operator="owner", require_seat=True,
    )
    prepared = log.prepare_revoke(
        target, RevokeRequest(owner="bob"), confirmed=True, operation_id=preview.operation_id,
        device_ids=preview.device_ids, seat_snapshot=seat, local_device="local",
        operator="owner", require_seat=True,
    )
    with pytest.raises(TailnetError) as missing_commit_seat:
        log.commit_revoke(
            target, prepared, upper_receipt="preserved", local_device="local",
            operator="owner", seat_snapshot=None,
        )
    assert missing_commit_seat.value.code == "REMOVAL_CONFIRMATION_STALE"
    assert revokes == []

    full_table: dict[str, Any] = {
        "tailnetId": "space-root", "revision": 1, "role": "authority",
        "authorityDeviceId": "local", "members": [_member_row("bob", "b1")],
    }
    full_revokes: list[dict[str, Any]] = []

    def full_rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        if op == "membership-status":
            return {"tailnets": [copy.deepcopy(full_table)]}
        full_revokes.append(copy.deepcopy(params))
        full_table["members"][0]["state"] = "tombstone"
        full_table["revision"] += 1
        return {"revision": full_table["revision"], "propagation": "lease-bounded"}

    full_svc = TailnetService(home=tmp_path / "full-replay", rpc=full_rpc)
    full_log = RemovalJournal(full_svc.home, full_svc)
    p = full_log.prepare_revoke(
        target, RevokeRequest(owner="bob"), confirmed=False, operation_id=None,
        device_ids=None, seat_snapshot=seat, local_device="local", operator="owner",
        require_seat=True,
    )
    prep = full_log.prepare_revoke(
        target, RevokeRequest(owner="bob"), confirmed=True, operation_id=p.operation_id,
        device_ids=p.device_ids, seat_snapshot=seat, local_device="local", operator="owner",
        require_seat=True,
    )
    empty_seat: dict[str, dict[str, Any]] = {"space-root": {}, "space-root-acl": {}}
    done = full_log.commit_revoke(
        target, prep, upper_receipt="committed", local_device="local",
        operator="owner", seat_snapshot=empty_seat,
    )
    assert done.phase == "complete" and len(full_revokes) == 1
    with pytest.raises(TailnetError) as unreadable_replay:
        full_log.prepare_revoke(
            target, RevokeRequest(owner="bob"), confirmed=False, operation_id=None,
            device_ids=None, seat_snapshot=None, local_device="local", operator="owner",
            require_seat=True,
        )
    assert unreadable_replay.value.code == "REMOVAL_CONFIRMATION_STALE"
    assert len(full_revokes) == 1
    replayed = full_log.prepare_revoke(
        target, RevokeRequest(owner="bob"), confirmed=False, operation_id=None,
        device_ids=None, seat_snapshot=empty_seat, local_device="local", operator="owner",
        require_seat=True,
    )
    assert replayed.phase == "complete" and replayed.operation_id == done.operation_id
    noseat = full_log.prepare_revoke(
        target, RevokeRequest(owner="bob"), confirmed=False, operation_id=None,
        device_ids=None, seat_snapshot=None, local_device="local", operator="owner",
    )
    assert noseat.phase == "complete" and noseat.operation_id == done.operation_id
