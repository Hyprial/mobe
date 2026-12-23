# Decision record (tailnet-module-unification slice 4, 2026-12-13):
# - Fail-first tests for TailnetRepinEngine, OfflineMembership, and shared
#   settings/hardening consolidation under core/edge/services/tailnet/maintenance/
#   while preserving TailnetMaintenance ownership+env wrapper and retiring
#   forwarding.membership.{settings,hardening}.
"""Focused tests for slice 4 tailnet maintenance consolidation."""

from __future__ import annotations

import importlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.user.device import DeviceRecord, write_device_record
import mobe.core.edge.services.forwarding.membership as forwarding_membership
from mobe.core.edge.services.forwarding.membership.maintenance import TailnetMaintenance
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.edge.services.tailnet import (
    OfflineMembership,
    TailnetRepinEngine,
    offline_rows,
    private_inbound,
    read_left_orgs as legacy_read_left_orgs,
    space_skip_reason,
    tailnet_settings,
)
from mobe.core.runtime.ports import TailnetPort, read_left_orgs
from mobe.daemon import OfflineMembership as DaemonOfflineMembership
from mobe.daemon import TailnetMaintenance as DaemonTailnetMaintenance

from tests.support.tailnet_membership import FakeMembershipSidecar, member


def test_maintenance_exports_and_online_port_isolation() -> None:
    assert DaemonOfflineMembership is OfflineMembership
    assert DaemonTailnetMaintenance is TailnetMaintenance
    assert issubclass(TailnetMaintenance, TailnetRepinEngine)
    assert not hasattr(TailnetPort, "repin")
    assert not hasattr(TailnetPort, "authority_repin")
    assert callable(tailnet_settings)
    assert callable(private_inbound)
    assert callable(read_left_orgs)
    assert callable(legacy_read_left_orgs)
    assert callable(offline_rows)
    assert callable(space_skip_reason)


def test_repin_engine_enforces_confirmation_backup_replay_and_conflict_archive(
    tmp_path: Path,
) -> None:
    fake = FakeMembershipSidecar(owner="alice", device_id="old")
    fake.seed("space", members=[fake.local, member("bob", "new")])
    calls: list[tuple[str, dict[str, Any]]] = []
    create_backup = True
    fences_closed: list[bool] = []

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        calls.append((op, dict(params)))
        result = fake.membership_request(op, params)
        if op == "authority-repin":
            backup = tmp_path / "repin.backup"
            if create_backup:
                backup.write_text("backup", encoding="utf-8")
            result["backupPath"] = str(backup)
        return result

    controller = SimpleNamespace(
        membership_request=rpc,
        close=lambda: calls.append(("close", {})),
    )

    def make_engine() -> TailnetRepinEngine:
        return TailnetRepinEngine(
            tmp_path,
            tmp_path / "state",
            acquire_fence=lambda _state_dir: SimpleNamespace(
                close=lambda: fences_closed.append(True)
            ),
            start_controller=lambda: controller,
        )

    with make_engine() as engine:
        preview = engine.prepare("space", "new")
        assert preview["deviceIds"] == ["new", "old"]
        with pytest.raises(ForwardingSidecarError) as unconfirmed:
            engine.commit(confirmed=False)
        assert unconfirmed.value.code == "CONFIRMATION_REQUIRED"
        assert not (tmp_path / "settings.json").exists()

        create_backup = False
        with pytest.raises(ForwardingSidecarError) as missing_backup:
            engine.commit(confirmed=True)
        assert missing_backup.value.code == "MEMBERSHIP_BACKUP_FAILED"
        assert not (tmp_path / "settings.json").exists()

    with make_engine() as engine:
        resumed = engine.prepare("space", "new")
        assert resumed["operationId"] == preview["operationId"]
        fake.tailnets["space"]["revision"] += 1
        fake.receipts.clear()
        with pytest.raises(ForwardingSidecarError) as conflict:
            engine.commit(confirmed=True)
        assert conflict.value.code == "REVISION_CONFLICT"
        assert not (tmp_path / "settings.json").exists()

        rebound = engine.prepare("space", "new")
        assert rebound["operationId"] != preview["operationId"]
        assert rebound["expectedRevision"] == 2
        create_backup = True
        done = engine.commit(confirmed=True)
        assert done["phase"] == "complete"
        assert done["restartRequired"] is True

    archives = list((tmp_path / "tailnet" / "maintenance").glob("*.conflict.json"))
    assert len(archives) == 1
    assert tailnet_settings(tmp_path)["authorities"]["space"]["deviceId"] == "new"
    assert len(fences_closed) == 2


def test_offline_membership_accepts_explicit_readonly_runtime_factory(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    write_device_record(
        home,
        DeviceRecord(
            device_id="dev-a",
            owner="alice",
            client_public="nodekey:" + ("11" * 32),
            server_public="nodekey:" + ("22" * 32),
        ),
    )
    closed: list[bool] = []
    fake_fs = SimpleNamespace(spaces=lambda: [])
    fake_runtime = SimpleNamespace(facade=fake_fs, close=lambda: closed.append(True))

    with OfflineMembership(
        home,
        tmp_path / "state",
        runtime_factory=lambda _state_dir, *, node_id, author: fake_runtime,
    ) as tool:
        assert tool.migration_status() == []
    assert closed == [True]


def test_retired_forwarding_membership_settings_and_hardening_modules_removed() -> None:
    for retired in (
        "mobe.core.edge.services.forwarding.membership.settings",
        "mobe.core.edge.services.forwarding.membership.hardening",
        "mobe.core.edge.services.forwarding.membership.hardening.offline",
        "mobe.core.edge.services.forwarding.membership.hardening.left_orgs",
    ):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(retired)
    assert not hasattr(forwarding_membership, "offline_rows")
    assert not hasattr(forwarding_membership, "space_skip_reason")
    assert hasattr(forwarding_membership, "attach")
    assert hasattr(forwarding_membership, "AttachReceipt")
    assert hasattr(forwarding_membership, "MembershipWireMixin")
