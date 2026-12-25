"""Legacy behavior controls for ``ps`` and its serving IPC route."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.application.onboarding import _OnboardingAssemblyMixin
from mobe.core.app.application.onboarding.bootstrap.dispatcher import (
    ACCOUNT_REQUIRED,
    WIRE_POLICY,
    BootstrapDispatcher,
)
from mobe.core.edge.api.ipc import router as ipc_router
from mobe.core.edge.api.ipc.ipc_stats import OTHER_KEY
from mobe.kernel import DaemonRequestError, WorkerBinding, bound_request, ipc_errors
from mobe.kernel.impl.contracts.channels.worker_channel import (
    METHOD_PARAMS,
    WorkerChannelError,
)
from tests.daemon.onboarding.wire.wire_support import OwnerlessHome, gateway_options
from tests.support.members import bring_member_online

from .support import (
    DAEMON_CORE_FIELDS,
    IPC_STATS_FIELDS,
    TOP_LEVEL_CORE_FIELDS,
    BlockingTransport,
    StaticTransport,
    base_application,
    close_application,
    install_refresh_authority,
    ipc_response,
    rich_application,
    wait_until,
)


class _OnboardingApp(_OnboardingAssemblyMixin):
    pass


class _OverloadedRequestOwner:
    def start(self, _method: str) -> None:
        return None


def test_minimal_and_rich_real_producer_state_projections(tmp_path: Path) -> None:
    minimal_app = base_application(tmp_path / "minimal")
    try:
        minimal = minimal_app.handle("ps", {})
        direct = minimal_app.ps({})
        assert set(minimal) == set(direct) == TOP_LEVEL_CORE_FIELDS
        assert minimal["daemon"]["ipcStats"]["processCpuSeconds"] <= (
            direct["daemon"]["ipcStats"]["processCpuSeconds"]
        )
        minimal_cmp = {
            **minimal,
            "daemon": {
                **minimal["daemon"],
                "ipcStats": {**minimal["daemon"]["ipcStats"], "processCpuSeconds": 0.0},
            },
        }
        direct_cmp = {
            **direct,
            "daemon": {
                **direct["daemon"],
                "ipcStats": {**direct["daemon"]["ipcStats"], "processCpuSeconds": 0.0},
            },
        }
        assert minimal_cmp == direct_cmp
        assert "refresh" not in minimal
        assert "pacGc" not in minimal
        assert set(minimal["daemon"]) == DAEMON_CORE_FIELDS
        assert set(minimal["daemon"]["ipcStats"]) == IPC_STATS_FIELDS
        assert minimal["daemon"]["running"] is True
        assert minimal["daemon"]["pid"] == os.getpid()
        assert minimal["daemon"]["nodeId"] == minimal_app.node_id
        assert minimal["daemon"]["owner"] == minimal_app.owner
        assert minimal["executionRuntimes"] == []
        assert minimal["interactiveSessions"] == []
        assert minimal["restore"]["degraded"] is False
        assert "degradedReason" not in minimal["restore"]
    finally:
        close_application(minimal_app)

    rich_app = rich_application(
        tmp_path / "rich",
        include_pac_gc=True,
        degraded_restore_reason="policy file corrupt",
    )
    try:
        rich = rich_app.handle("ps", {})
        assert set(rich) == TOP_LEVEL_CORE_FIELDS | {"pacGc"}
        assert "refresh" not in rich
        assert rich["pacGc"]["lastRemovedCount"] == 1
        assert rich["outboxCount"] == 3
        assert rich["custodyCount"] == 1
        assert rich["meshNodes"] == [rich_app.node_id, "peer-node"]
        assert rich["mailboxes"] == ["mailbox-node"]
        assert len(rich["adapters"]) == 1
        assert rich["adapters"][0]["name"] == "lark-main"
        assert len(rich["orphanProcesses"]) == 1
        assert rich["orphanPersistence"] == {"persisted": 1, "reclaimed": 0}
        assert len(rich["pendingMessages"]) == 2
        assert {item["messageId"] for item in rich["pendingMessages"]} == {
            "msg-jev-1",
            "msg-jev-2",
        }
        assert rich["historicalInboxRecipients"] == [
            {
                "recipient": f"agent:{rich_app.owner}:old-node:worker",
                "currentRecipient": rich_app._agent_address("worker"),
                "pending": 2,
            }
        ]

        agent_names = {row["actor"] for row in rich["agents"]}
        assert "worker" in agent_names
        assert "helper" in agent_names
        assert "mobe-user" not in agent_names
        for row in rich["agents"]:
            assert "entityToken" not in row

        connectors_by_id = {row["id"]: row for row in rich["connectors"]}
        assert connectors_by_id["jev:jev-bot"]["queueDepth"] == 1
        assert connectors_by_id["claude:dormant-bot"]["running"] is False
        assert connectors_by_id["claude:dormant-bot"]["restoreStatus"] == "idle-suppressed"
        assert connectors_by_id["agy:blocked-bot"]["restoreStatus"] == "blocked"
        assert connectors_by_id["agy:blocked-bot"]["blockReason"] == "provider-quota"

        restore = rich["restore"]
        assert restore["suppressedCount"] == 1
        assert restore["oldestIdleAgeMs"] == 17 * 3_600_000
        assert restore["blockedCount"] == 1
        assert isinstance(restore["oldestBlockedAgeMs"], int)
        assert restore["unknownActivityCount"] == 1
        assert restore["degraded"] is True
        assert restore["degradedReason"] == "policy file corrupt"
    finally:
        close_application(rich_app)


def test_what_the_organizations_need_is_reported_only_when_there_is_something(tmp_path: Path) -> None:
    app = base_application(tmp_path / "notices")
    texts: list[str] = []
    try:
        app._signed_roster = SimpleNamespace(notices=lambda: list(texts))
        assert set(app.ps({})) == TOP_LEVEL_CORE_FIELDS
        texts.append("organization text")
        answer = app.handle("ps", {})
        assert set(answer) == TOP_LEVEL_CORE_FIELDS | {"orgNotices"}
        assert answer["orgNotices"] == texts
    finally:
        close_application(app)


def test_retained_refresh_selector_accepted_coalesced_settled_and_failed(
    tmp_path: Path,
) -> None:
    app = base_application(tmp_path)
    blocking = BlockingTransport({"state": "open", "generation": 4})
    app._transport = blocking  # type: ignore[assignment]
    try:
        first = app.handle("ps", {"refresh": True})
        assert blocking.entered.wait(2.0)
        assert first["refresh"]["accepted"] is True
        assert first["refresh"]["queued"] is True
        assert first["refresh"]["coalesced"] is False
        op_id = first["refresh"]["operationId"]
        assert isinstance(op_id, str) and op_id.startswith("status-refresh:")
        assert first["zenoh"]["session"]["refreshOperationId"] == op_id
        assert first["zenoh"]["session"]["refreshState"] == "queued"

        second = app.handle("ps", {"refresh": True})
        assert second["refresh"] == {
            "accepted": True,
            "queued": True,
            "operationId": op_id,
            "coalesced": True,
        }

        blocking.release.set()
        wait_until(
            lambda: app.handle("ps", {"refreshOperationId": op_id})["zenoh"]["session"][
                "refreshState"
            ]
            == "settled"
        )
        settled = app.handle("ps", {"refreshOperationId": op_id})
        assert "refresh" not in settled
        assert settled["zenoh"]["session"]["state"] == "open"
        assert settled["zenoh"]["session"]["generation"] == 4
        assert settled["zenoh"]["session"]["refreshOperationId"] == op_id
        assert settled["zenoh"]["session"]["refreshState"] == "settled"
        assert settled["zenoh"]["session"]["lastError"] is None

        app._transport = StaticTransport(error=RuntimeError("session probe boom"))  # type: ignore[assignment]
        failed_req = app.handle("ps", {"refresh": True})
        failed_op = failed_req["refresh"]["operationId"]
        assert isinstance(failed_op, str)
        wait_until(
            lambda: app.handle("ps", {"refreshOperationId": failed_op})["zenoh"][
                "session"
            ]["refreshState"]
            == "failed"
        )
        failed = app.handle("ps", {"refreshOperationId": failed_op})
        assert failed["zenoh"]["session"]["refreshOperationId"] == failed_op
        assert failed["zenoh"]["session"]["refreshState"] == "failed"
        assert "RuntimeError: session probe boom" in str(
            failed["zenoh"]["session"]["lastError"]
        )

        assert app._status_refresh.close()
        closed_refresh = app.handle("ps", {"refresh": True})
        assert closed_refresh["refresh"]["accepted"] is False
        assert closed_refresh["refresh"]["queued"] is False
        assert closed_refresh["refresh"]["coalesced"] is False
        assert isinstance(closed_refresh["refresh"]["operationId"], str)
    finally:
        blocking.release.set()
        close_application(app)


@pytest.mark.parametrize("value", [False, 1, 0, "true", None, [], {"legacy": True}])
def test_non_boolean_true_refresh_and_tailnet_values_omit_refresh_block(
    tmp_path: Path, value: Any
) -> None:
    app = base_application(tmp_path)
    try:
        for field in ("refresh", "refreshTailnetStatus"):
            result = app.handle("ps", {field: value})
            assert "refresh" not in result
    finally:
        close_application(app)


def test_refresh_tailnet_status_branch_and_refresh_precedence(tmp_path: Path) -> None:
    app = base_application(tmp_path)
    app._transport = StaticTransport({"state": "open", "generation": 2})  # type: ignore[assignment]
    try:
        tailnet_only = app.handle("ps", {"refreshTailnetStatus": True})
        assert tailnet_only["refresh"] == {
            "accepted": False,
            "queued": False,
            "operationId": None,
            "coalesced": False,
            "reason": "TAILNET_STATUS_PRODUCER_UNAVAILABLE",
        }
        assert tailnet_only["tailnet"]["supported"] is False
        assert tailnet_only["tailnet"]["reason"] == "TAILNET_STATUS_PRODUCER_UNAVAILABLE"

        both = app.handle("ps", {"refresh": True, "refreshTailnetStatus": True})
        assert both["refresh"]["accepted"] is True
        assert both["refresh"]["queued"] is True
        assert "reason" not in both["refresh"]
    finally:
        close_application(app)


@pytest.mark.parametrize("bad_op", [None, 123, True, False, [], {"id": "x"}])
def test_refresh_operation_id_unknown_expired_and_non_string_branches(
    tmp_path: Path, bad_op: Any
) -> None:
    now_ms = [50_000]
    app = base_application(tmp_path)
    install_refresh_authority(
        app,
        clock_ms=lambda: now_ms[0],
        settlement_limit=1,
        settlement_retention_ms=1_000,
    )
    app._transport = StaticTransport({"state": "open", "generation": 9})  # type: ignore[assignment]
    try:
        first_op = app.handle("ps", {"refresh": True})["refresh"]["operationId"]
        wait_until(
            lambda: app.handle("ps", {"refreshOperationId": first_op})["zenoh"][
                "session"
            ]["refreshState"]
            == "settled"
        )

        unknown = app.handle("ps", {"refreshOperationId": "status-refresh:never-seen"})
        assert unknown["zenoh"]["session"]["refreshOperationId"] == "status-refresh:never-seen"
        assert unknown["zenoh"]["session"]["refreshState"] == "unknown-expired"
        assert unknown["zenoh"]["session"]["lastError"] is None

        empty_str = app.handle("ps", {"refreshOperationId": ""})
        assert empty_str["zenoh"]["session"]["refreshOperationId"] == ""
        assert empty_str["zenoh"]["session"]["refreshState"] == "unknown-expired"

        non_string = app.handle("ps", {"refreshOperationId": bad_op})
        assert non_string["zenoh"]["session"]["refreshOperationId"] == first_op
        assert non_string["zenoh"]["session"]["refreshState"] == "settled"

        now_ms[0] += 2_000
        expired = app.handle("ps", {"refreshOperationId": first_op})
        assert expired["zenoh"]["session"]["refreshOperationId"] == first_op
        assert expired["zenoh"]["session"]["refreshState"] == "unknown-expired"
    finally:
        close_application(app)


def test_open_extra_params_are_accepted_without_error(tmp_path: Path) -> None:
    app = base_application(tmp_path)
    try:
        result = app.handle(
            "ps",
            {
                "legacyExtension": {"any": [None, True, 3, "value"]},
                "unusedFlag": True,
            },
        )
        assert result["daemon"]["running"] is True
        assert "refresh" not in result
    finally:
        close_application(app)


def test_caller_visibility_and_transport_isolation_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = base_application(tmp_path / "serving")
    try:
        worker = app.agents.create("worker")
        peer = app.agents.create("peer")
        bring_member_online(app, "peer", "peer-session", cwd=str(tmp_path))

        operator_view = app.handle("ps", {}, _trusted_message_origin="ipc")
        peer_view = app.handle(
            "ps",
            {"actor": peer.uri, "sessionRef": "peer-session"},
            _trusted_message_origin="ipc",
        )
        stale_view = app.handle(
            "ps",
            {"actor": peer.uri, "sessionRef": "stale-session"},
            _trusted_message_origin="worker",
        )
        adapter_view = app.handle("ps", {}, _trusted_message_origin="adapter")

        expected_actors = {worker.uri, peer.uri}
        for view in (operator_view, peer_view, stale_view, adapter_view):
            assert {row["uri"] for row in view["agents"]} == expected_actors

        assert "ps" not in METHOD_PARAMS
        binding = WorkerBinding(peer.uri, "peer-session", app.epoch)
        with pytest.raises(WorkerChannelError) as relay_err:
            bound_request(
                {"version": 1, "id": "relay-ps", "method": "ps", "params": {}},
                binding,
            )
        assert relay_err.value.code == ipc_errors.METHOD_NOT_FOUND
    finally:
        close_application(app)

    monkeypatch.delenv("MOBE_OWNER", raising=False)
    ownerless = OwnerlessHome()
    try:
        dispatcher = BootstrapDispatcher.admit(
            app=_OnboardingApp(),
            home=ownerless.home,
            state_dir=ownerless.state,
            socket_path=ownerless.socket,
            policy=WIRE_POLICY,
            gateway_options=gateway_options(),
        )
        try:
            with pytest.raises(DaemonRequestError) as bootstrap_err:
                dispatcher.call("ps", {})
            assert bootstrap_err.value.code == ACCOUNT_REQUIRED
            assert bootstrap_err.value.data == {
                "reason": ACCOUNT_REQUIRED,
                "phase": "bootstrap",
                "method": "ps",
            }
        finally:
            dispatcher.close()
    finally:
        ownerless.cleanup()


def test_existing_wire_restore_gate_and_admission_errors(tmp_path: Path) -> None:
    app = base_application(tmp_path)
    try:
        app._restore_done.clear()
        with pytest.raises(ipc_errors.DaemonRestoringError) as restoring:
            app.handle("ps", {})
        assert restoring.value.code == ipc_errors.DAEMON_RESTORING

        wire_restoring = ipc_response(app, "ps", {})
        assert wire_restoring["error"]["code"] == ipc_errors.DAEMON_RESTORING
        app._restore_done.set()

        for invalid_params in ([], "ps", 123, True):
            wire_invalid = ipc_response(app, "ps", invalid_params)
            assert wire_invalid["error"]["code"] == ipc_errors.INVALID_ARGUMENT
            assert wire_invalid["error"]["message"] == "params must be an object"

        wire_tty = ipc_response(app, "ps", {}, extra_frame={"ttyHandoff": True})
        assert wire_tty["error"]["code"] == ipc_errors.INVALID_ARGUMENT

        previous_owner = app._ipc_request_owner
        app._ipc_request_owner = _OverloadedRequestOwner()  # type: ignore[assignment]
        try:
            wire_unavailable = ipc_response(app, "ps", {})
            assert wire_unavailable["error"]["code"] == ipc_errors.DAEMON_UNAVAILABLE
        finally:
            app._ipc_request_owner = previous_owner
    finally:
        close_application(app)


def test_daemon_ipc_stats_charges_ps_wire_calls_and_errors_without_folding(
    tmp_path: Path,
) -> None:
    assert "ps" in ipc_router._IPC_STATS_METHODS
    app = base_application(tmp_path)
    try:
        in_process_before = app.handle("ps", {})["daemon"]["ipcStats"]
        assert "ps" not in in_process_before["methods"]

        ok_reply = ipc_response(app, "ps", {})
        assert "error" not in ok_reply
        after_ok = app.handle("ps", {})["daemon"]["ipcStats"]
        ps_row = after_ok["methods"]["ps"]
        assert ps_row["calls"] == 1
        assert ps_row["errors"] == 0
        assert ps_row["threadCpuMs"] >= 0
        assert ps_row["wallMs"] >= 0
        assert OTHER_KEY not in after_ok["methods"]

        app._restore_done.clear()
        restoring_reply = ipc_response(app, "ps", {})
        assert restoring_reply["error"]["code"] == ipc_errors.DAEMON_RESTORING
        app._restore_done.set()

        previous_owner = app._ipc_request_owner
        app._ipc_request_owner = _OverloadedRequestOwner()  # type: ignore[assignment]
        try:
            overload_reply = ipc_response(app, "ps", {})
            assert overload_reply["error"]["code"] == ipc_errors.DAEMON_UNAVAILABLE
        finally:
            app._ipc_request_owner = previous_owner

        after_errors = app.handle("ps", {})["daemon"]["ipcStats"]
        assert after_errors["methods"]["ps"]["calls"] == 3
        assert after_errors["methods"]["ps"]["errors"] == 2
        assert OTHER_KEY not in after_errors["methods"]
    finally:
        close_application(app)
