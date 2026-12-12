# Decision record:
# - Legacy control suite pins the current serving router, bootstrap dispatcher,
#   bootstrap wire host, restore-light gate, IPC stats, and worker-channel
#   authorization behavior before declaration migration.
# - Count pins on METHOD_REGISTRY, ROUTER_ONLY_METHODS, and baseline ledgers
#   are deliberately omitted so parallel slices do not collide.
"""Legacy control tests for existing ping and shutdown dispatch behavior."""

from __future__ import annotations

import pytest

from mobe.core.edge.api.ipc import router as ipc_router
from mobe.core.edge.api.request_catalog.maintenance.status import daemon_status
from mobe.kernel import (
    DaemonLaunchResult,
    DaemonRequestError,
    WorkerBinding,
    bound_request,
    ipc_errors,
)
from mobe.kernel.impl.contracts.channels.worker_channel import METHOD_PARAMS, WorkerChannelError

from .support import (
    INVALID_EXPECTED_EPOCHS,
    LEGACY_EXTENSION_PARAMS,
    MinimalRestoreRouter,
    RESTORE_LIGHT_METHODS,
    UNRELATED_RESTORE_BLOCKED_METHODS,
    assert_bootstrap_ping_shape,
    assert_serving_ping_shape,
    assert_shutdown_shape,
    ipc_response_via_timed_handle,
    isolated_app_context,
    open_bootstrap_dispatcher,
)


def test_restore_light_and_stats_tables_contain_ping_and_shutdown() -> None:
    assert {"ping", "shutdown", "daemon.catalog"} <= ipc_router._RESTORE_GATE_LIGHT_METHODS
    assert {"ping", "shutdown"} <= ipc_router._IPC_STATS_METHODS
    for method in UNRELATED_RESTORE_BLOCKED_METHODS:
        assert method not in ipc_router._RESTORE_GATE_LIGHT_METHODS


def test_minimal_router_serves_ping_during_restore_without_business_objects() -> None:
    router = MinimalRestoreRouter(restoring=True, epoch="epoch-legacy-ping")
    result = router.handle("ping", dict(LEGACY_EXTENSION_PARAMS))
    assert_serving_ping_shape(
        result,
        expected_phase="restoring",
        expected_restore_pending=True,
        expected_epoch="epoch-legacy-ping",
        expected_socket=router.socket_path,
        expected_node_id=router.node_id,
        expected_owner=router.owner,
    )


def test_minimal_router_serves_shutdown_during_restore_without_business_objects() -> None:
    router = MinimalRestoreRouter(restoring=True)
    result = router.handle("shutdown", {"expectedEpoch": router.epoch, **LEGACY_EXTENSION_PARAMS})

    assert_shutdown_shape(
        result,
        expected_epoch=router.epoch,
        expected_state_dir=router.state_dir,
    )
    assert router.stops == ["ipc-shutdown"]


@pytest.mark.parametrize("method", UNRELATED_RESTORE_BLOCKED_METHODS)
def test_minimal_router_refuses_unrelated_methods_during_restore(method: str) -> None:
    router = MinimalRestoreRouter(restoring=True)
    with pytest.raises(ipc_errors.DaemonRestoringError) as caught:
        router.handle(method, {})
    assert caught.value.code == ipc_errors.DAEMON_RESTORING


@pytest.mark.parametrize(
    ("restoring", "reconciled", "expected_phase", "expected_pending"),
    [
        (True, False, "restoring", True),
        (False, False, "serving", False),
        (False, True, "reconciled", False),
    ],
)
def test_serving_app_ping_is_pure_in_memory_projection_across_phases(
    restoring: bool,
    reconciled: bool,
    expected_phase: str,
    expected_pending: bool,
) -> None:
    with isolated_app_context(poison_heavy_state=True) as app:
        if restoring:
            app._restore_done.clear()
        else:
            app._restore_done.set()
        if reconciled:
            app._readiness_first_round.set()
        else:
            app._readiness_first_round.clear()

        result = app.handle("ping", {})
        assert_serving_ping_shape(
            result,
            expected_phase=expected_phase,
            expected_restore_pending=expected_pending,
            expected_epoch=app.epoch,
            expected_socket=app.socket_path,
            expected_node_id=app.node_id,
            expected_owner=app.owner,
        )
        launched = DaemonLaunchResult.existing(result)
        assert launched.running is True
        assert launched.epoch == app.epoch
        assert launched.phase == expected_phase
        if not restoring:
            status = daemon_status(app, {})
            assert status == {
                "running": True,
                "version": result["version"],
                "phase": expected_phase,
            }


def test_serving_app_shutdown_acknowledges_and_schedules_stop() -> None:
    with isolated_app_context() as app:
        stops: list[tuple[str, int | None]] = []
        app._request_stop = lambda source, sig=None: stops.append((source, sig))  # type: ignore[method-assign]
        app._inbox = object()  # type: ignore[assignment]
        app._harnesses = object()  # type: ignore[assignment]
        app._presence = object()  # type: ignore[assignment]

        result = app.handle(
            "shutdown",
            {"expectedEpoch": app.epoch, **LEGACY_EXTENSION_PARAMS},
        )
        assert_shutdown_shape(
            result,
            expected_epoch=app.epoch,
            expected_state_dir=app.state_dir,
        )
        assert stops == [("ipc-shutdown", None)]


def test_serving_app_shutdown_rejects_mismatched_and_invalid_epochs_without_stop() -> None:
    with isolated_app_context() as app:
        stops: list[str] = []
        app._request_stop = lambda source, sig=None: stops.append(source)  # type: ignore[method-assign]
        app._inbox = object()  # type: ignore[assignment]
        app._harnesses = object()  # type: ignore[assignment]
        app._presence = object()  # type: ignore[assignment]

        with pytest.raises(DaemonRequestError) as mismatch:
            app.handle("shutdown", {"expectedEpoch": "stale-epoch"})
        assert mismatch.value.code == "DAEMON_EPOCH_MISMATCH"
        assert mismatch.value.data is None
        assert stops == []

        for invalid in INVALID_EXPECTED_EPOCHS:
            with pytest.raises(DaemonRequestError) as bad:
                app.handle("shutdown", {"expectedEpoch": invalid})
            assert bad.value.code == ipc_errors.INVALID_ARGUMENT
            assert bad.value.data is None
        assert stops == []


def test_worker_channel_excludes_and_refuses_ping_and_shutdown() -> None:
    binding = WorkerBinding(
        actor="agent:owner:node:worker",
        session_ref="session-1",
        daemon_epoch="epoch-1",
    )
    for method in RESTORE_LIGHT_METHODS:
        assert method not in METHOD_PARAMS
        with pytest.raises(WorkerChannelError) as caught:
            bound_request(
                {"version": 1, "id": "w1", "method": method, "params": {}},
                binding,
            )
        assert caught.value.code == ipc_errors.METHOD_NOT_FOUND


def test_bootstrap_dispatcher_answers_ping_and_preserves_launch_result() -> None:
    with open_bootstrap_dispatcher() as (dispatcher, _home, state):
        ping = dispatcher.call("ping", dict(LEGACY_EXTENSION_PARAMS))
        assert_bootstrap_ping_shape(
            ping,
            expected_epoch=dispatcher.epoch,
            expected_socket=state / "daemon.sock",
        )
        launched = DaemonLaunchResult.existing(ping)
        assert launched.running is True
        assert launched.epoch == dispatcher.epoch
        assert launched.phase == "bootstrap"


def test_ipc_stats_record_ping_and_shutdown_through_timed_handle_only() -> None:
    with isolated_app_context() as app:
        stops: list[str] = []
        app._request_stop = lambda source, sig=None: stops.append(source)  # type: ignore[method-assign]
        app._inbox = object()  # type: ignore[assignment]
        app._harnesses = object()  # type: ignore[assignment]
        app._presence = object()  # type: ignore[assignment]

        app.handle("ping", {})
        assert "ping" not in app._ipc_stats_snapshot()["methods"]

        ping_reply = ipc_response_via_timed_handle(app, "ping", {})
        assert "result" in ping_reply
        mismatch_reply = ipc_response_via_timed_handle(
            app, "shutdown", {"expectedEpoch": "wrong-epoch"}
        )
        assert mismatch_reply["error"]["code"] == "DAEMON_EPOCH_MISMATCH"
        ok_reply = ipc_response_via_timed_handle(app, "shutdown", {})
        assert ok_reply["result"]["stopping"] is True
        assert stops == ["ipc-shutdown"]

        methods = app._ipc_stats_snapshot()["methods"]
        assert methods["ping"]["calls"] == 1
        assert methods["ping"]["errors"] == 0
        assert methods["shutdown"]["calls"] == 2
        assert methods["shutdown"]["errors"] == 1
        assert methods["shutdown"]["errorCodes"] == {"DAEMON_EPOCH_MISMATCH": 1}
