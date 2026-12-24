"""Consumer field pins for CLI, Lark, and blackbox readers of ``ps``."""

from __future__ import annotations

import copy
import shutil
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.cli.commands.common import support as cli_support
from mobe.cli.commands.daemon import commands as daemon_commands
from mobe.cli.commands.daemon import restart as daemon_restart
from mobe.cli.commands.doctor import commands as doctor_commands
from mobe.cli.commands.doctor.checks.agy import agy_doctor_checks
from mobe.cli.commands.doctor.zenoh import _zenoh_doctor_check
from mobe.cli.commands.init.init import _zenoh_endpoint_warning
from mobe.cli.commands.upgrade import commands as upgrade_commands
from mobe.cli.commands.workflow import overview as workflow_overview
from mobe.core.edge.adapters.platform.lark.worker import (
    daemon_link as lark_daemon_link,
)
from mobe.kernel import ipc_errors

from .support import close_application, rich_application


def _with_additive_projection_fields(payload: dict[str, Any]) -> dict[str, Any]:
    """Return a deep copy of ``payload`` augmented with additive future fields."""

    extended = copy.deepcopy(payload)
    extended["futureTopProjection"] = {"version": 1, "items": [None, True, 3, "ok"]}
    extended["daemon"]["futureDaemonMetric"] = {"depth": 0}
    extended["zenoh"]["futureZenohField"] = "additive"
    extended["zenoh"]["session"]["futureSessionField"] = 1
    extended["restore"]["futureRestoreField"] = False
    extended["duplicateInstance"]["futureDuplicateField"] = []
    extended["maintenance"]["futureMaintenanceField"] = 0
    extended["forwarding"]["futureForwardingField"] = "ok"
    extended["tailnet"]["futureTailnetField"] = None
    extended["workflowWorkerCleanup"]["futureCleanupField"] = True
    if isinstance(extended.get("pacGc"), dict):
        extended["pacGc"]["futurePacGcField"] = "ok"
    for key in ("agents", "connectors", "adapters", "pendingMessages"):
        for row in extended.get(key, []):
            if isinstance(row, dict):
                row["futureRowField"] = {"additive": True}
    return extended


def _from_older_daemon(payload: dict[str, Any]) -> dict[str, Any]:
    """Return ``payload`` as a daemon without ``zenoh.transport`` answers it."""

    older = copy.deepcopy(payload)
    del older["zenoh"]["transport"]
    return older


class _CliError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _stub_cli_services(
    handler: Any,
    *,
    captured: list[Any] | None = None,
) -> SimpleNamespace:
    def execute(
        operation: Any,
        *,
        json_output: bool = False,
        ensure_daemon: bool = True,
    ) -> Any:
        del json_output, ensure_daemon
        value = operation()
        if captured is not None:
            captured.append(value)
        return value

    return SimpleNamespace(
        CliError=_CliError,
        time=time,
        runtime=SimpleNamespace(request=handler, execute=execute),
    )


def test_cli_daemon_status_probe_restart_and_upgrade_consume_real_and_extended_ps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = rich_application(tmp_path)
    try:
        real_ps = app.handle("ps", {})
    finally:
        close_application(app)

    for variant in (
        real_ps, _with_additive_projection_fields(real_ps), _from_older_daemon(real_ps)
    ):
        assert cli_support._probe_reports_running(variant) is True

        calls: list[tuple[str, dict[str, Any]]] = []

        def probe_request(method: str, **kwargs: Any) -> dict[str, Any]:
            calls.append((method, kwargs))
            if method == "ping":
                raise _CliError(ipc_errors.METHOD_NOT_FOUND, "no ping")
            assert method == "ps"
            return variant

        monkeypatch.setattr(
            cli_support, "get_services", lambda: _stub_cli_services(probe_request)
        )
        probed = cli_support._daemon_probe(timeout=1.0)
        assert probed["daemon"]["running"] is True
        assert [name for name, _ in calls] == ["ping", "ps"]

        captured: list[Any] = []
        services = _stub_cli_services(
            lambda method, **kwargs: variant if method == "ps" else {},
            captured=captured,
        )
        monkeypatch.setattr(daemon_commands, "get_services", lambda: services)
        daemon_commands.daemon_status(json_output=True)
        assert captured[0]["ok"] is True
        assert captured[0]["daemon"]["running"] is True
        assert captured[0]["daemon"]["pid"] == real_ps["daemon"]["pid"]
        assert captured[0]["daemon"]["epoch"] == real_ps["daemon"]["epoch"]
        assert captured[0]["daemon"]["nodeId"] == real_ps["daemon"]["nodeId"]

        monkeypatch.setattr(daemon_restart, "get_services", lambda: services)
        restart_status = daemon_restart._restart_status()
        assert restart_status is not None
        identity = daemon_restart._daemon_restart_identity(restart_status)
        assert identity == {
            "running": True,
            "pid": real_ps["daemon"]["pid"],
            "epoch": real_ps["daemon"]["epoch"],
            "version": real_ps["daemon"]["version"],
        }
        interrupted = daemon_restart._interrupted_turns(restart_status)
        assert interrupted == [
            {
                "actor": "jev-bot",
                "harness": "jev",
                "inFlight": 1,
            }
        ]

        monkeypatch.setattr(upgrade_commands, "get_services", lambda: services)
        assert upgrade_commands._pending_connector_count() == 2


def test_cli_doctor_and_workflow_overview_consumers_accept_real_and_extended_ps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = rich_application(tmp_path, include_pac_gc=True)
    try:
        real_ps = app.handle("ps", {})
    finally:
        close_application(app)

    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")

    for variant in (
        real_ps, _with_additive_projection_fields(real_ps), _from_older_daemon(real_ps)
    ):
        zenoh_check = _zenoh_doctor_check(variant)
        assert zenoh_check["status"] == "ok"
        assert zenoh_check["metrics"].get("transport") == variant["zenoh"].get("transport")
        assert _zenoh_endpoint_warning(variant) is None
        duplicate = doctor_commands._duplicate_instance_doctor_check(variant)
        assert duplicate is not None and duplicate["status"] == "ok"
        maintenance = doctor_commands._maintenance_doctor_check(variant)
        assert maintenance is not None and maintenance["status"] == "ok"
        agy_checks = agy_doctor_checks(variant)
        assert len(agy_checks) == 1 and agy_checks[0]["status"] == "ok"
        lark = doctor_commands._lark_inbound_doctor_check(variant)
        assert lark is not None and lark["status"] == "ok"
        assert doctor_commands._mcp_channel_doctor_check(variant) is None
        historical = doctor_commands._historical_inbox_doctor_check(variant)
        assert historical is not None and historical["status"] == "warn"
        assert historical["metrics"]["pending"] == 2
        restore = doctor_commands._restore_doctor_check(variant)
        assert restore is not None and restore["status"] == "warn"
        assert doctor_commands._workflow_worker_cleanup_doctor_check(variant) is None
        pac_gc = doctor_commands._pac_gc_doctor_check(variant)
        assert pac_gc is not None and pac_gc["status"] == "ok"

        seen_ps: list[tuple[str, Any]] = []

        def overview_request(method: str, params: Any = None, **kwargs: Any) -> dict[str, Any]:
            del kwargs
            seen_ps.append((method, params))
            if method == "ps":
                return variant
            if method == "org.resolve":
                raise _CliError("ORG_UNAVAILABLE", "isolated test")
            return {"graphs": [], "routines": [], "runs": []}

        monkeypatch.setattr(
            workflow_overview,
            "get_services",
            lambda: _stub_cli_services(overview_request),
        )
        monkeypatch.setattr(workflow_overview, "_identity", lambda: {"actor": "user:op"})
        model, _ = workflow_overview._overview_model(False, 7)
        assert model["node"] == real_ps["daemon"]["nodeId"]
        assert ("ps", {}) in seen_ps


def test_lark_agent_directory_consumes_real_and_extended_ps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = rich_application(tmp_path)
    try:
        real_ps = app.handle("ps", {})
        worker_uri = app._agent_address("worker")
    finally:
        close_application(app)

    for variant in (
        real_ps, _with_additive_projection_fields(real_ps), _from_older_daemon(real_ps)
    ):
        def fake_ipc(_socket: Path, method: str, _params: dict[str, Any]) -> dict[str, Any]:
            if method == "ps":
                return variant
            if method == "targets":
                return {
                    "targets": [
                        {
                            "targetKind": "agent",
                            "targetUri": worker_uri,
                            "actor": worker_uri,
                            "status": "online",
                        }
                    ]
                }
            if method == "adapter.list":
                return {
                    "adapters": [
                        {"name": "lark-main", "agent": worker_uri},
                    ]
                }
            raise AssertionError(method)

        monkeypatch.setattr(lark_daemon_link, "_ipc", fake_ipc)
        routes = lark_daemon_link._Routes(
            gateway_name="lark-main",
            socket_path=tmp_path / "daemon.sock",
        )
        entries = {entry.name: entry for entry in routes.list_agent_directory()}
        assert "worker" in entries
        assert entries["worker"].status == "running"
        assert entries["worker"].bound_adapters == ("lark-main",)
        assert entries["worker"].preferred_harness == "claude"
        assert "mobe-user" not in entries


def test_blackbox_e2e_consumers_pin_required_ps_fields_without_rejecting_extensions(
    tmp_path: Path,
) -> None:
    app = rich_application(tmp_path)
    try:
        real_ps = app.handle("ps", {})
        worker_uri = app._agent_address("worker")
    finally:
        close_application(app)

    for variant in (
        real_ps, _with_additive_projection_fields(real_ps), _from_older_daemon(real_ps)
    ):
        daemon = variant["daemon"]
        assert isinstance(daemon["running"], bool) and daemon["running"] is True
        assert isinstance(daemon["owner"], str) and daemon["owner"]
        assert isinstance(daemon["epoch"], str) and daemon["epoch"]
        assert isinstance(daemon["nodeId"], str) and daemon["nodeId"]

        zenoh = variant["zenoh"]
        assert isinstance(zenoh["listen"], list)
        assert isinstance(zenoh["connect"], list)

        assert isinstance(variant["outboxCount"], int)
        assert isinstance(variant["custodyCount"], int)
        assert isinstance(variant["interactiveSessions"], list)
        assert isinstance(variant["forwarding"], dict)

        pending_ids = [item["messageId"] for item in variant["pendingMessages"]]
        delivery_ids = [item["deliveryId"] for item in variant["pendingMessages"]]
        assert set(pending_ids) == {"msg-jev-1", "msg-jev-2"}
        assert all(isinstance(item, str) and item for item in delivery_ids)

        adapters_by_name = {item["name"]: item for item in variant["adapters"]}
        assert adapters_by_name["lark-main"]["status"] == "online"

        worker_row = next(row for row in variant["agents"] if row["uri"] == worker_uri)
        for row in variant["agents"]:
            assert {"hosted", "hostedBy"}.isdisjoint(row)
        assert isinstance(worker_row["status"], str)
        assert "userAgent" not in variant
