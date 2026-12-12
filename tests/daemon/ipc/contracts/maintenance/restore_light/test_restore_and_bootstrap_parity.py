# Decision record:
# - Isolated producer and local IPC wire parity suite covering serving restore
#   behavior, shutdown acknowledgement and stop scheduling, expectedEpoch
#   mismatch and type semantics, bootstrap admission and same-name results,
#   invalid non-object params, legacy field extensions, and restore-gate
#   refusal of unrelated methods.
"""Isolated producer and wire parity tests for ping and shutdown."""

from __future__ import annotations

import os
from dataclasses import replace
from typing import Any

import pytest

from mobe.kernel import RequestPortError, ipc_errors

from .support import (
    INVALID_EXPECTED_EPOCHS,
    LEGACY_EXTENSION_PARAMS,
    NON_OBJECT_PARAMS,
    RESTORE_LIGHT_METHODS,
    UNRELATED_RESTORE_BLOCKED_METHODS,
    assert_bootstrap_ping_shape,
    assert_serving_ping_shape,
    assert_shutdown_shape,
    isolated_app_context,
    open_bootstrap_wire,
    running_serving_daemon,
)


def test_serving_wire_ping_keeps_identical_projection_across_restore_and_serving() -> None:
    with running_serving_daemon(release_restore=False) as daemon:
        during_restore = daemon.ask("ping", LEGACY_EXTENSION_PARAMS)
        assert_serving_ping_shape(
            during_restore,
            expected_phase="restoring",
            expected_restore_pending=True,
            expected_epoch=daemon.app.epoch,
            expected_socket=daemon.app.socket_path,
            expected_node_id=daemon.app.node_id,
            expected_owner=daemon.app.owner,
        )
        assert not daemon.blocked.finished.is_set()

        daemon.blocked.release.set()
        assert daemon.app._restore_done.wait(3.0), "restore gate never opened"

        serving = daemon.ask("ping", {})
        assert_serving_ping_shape(
            serving,
            expected_phase="serving",
            expected_restore_pending=False,
            expected_epoch=daemon.app.epoch,
            expected_socket=daemon.app.socket_path,
            expected_node_id=daemon.app.node_id,
            expected_owner=daemon.app.owner,
        )
        assert set(during_restore) == set(serving)

        daemon.app._readiness_first_round.set()
        reconciled = daemon.ask("ping", {})
        assert_serving_ping_shape(
            reconciled,
            expected_phase="reconciled",
            expected_restore_pending=False,
            expected_epoch=daemon.app.epoch,
            expected_socket=daemon.app.socket_path,
            expected_node_id=daemon.app.node_id,
            expected_owner=daemon.app.owner,
        )
        assert set(reconciled) == set(serving)


def test_serving_ping_reports_populated_identity_metadata_when_configured() -> None:
    settings = {
        "owner": "configured-owner",
        "identityMode": "oidc",
        "identityIssuer": "https://issuer.example.test",
    }
    with isolated_app_context(
        owner="configured-owner",
        identity_settings=settings,
        poison_heavy_state=True,
    ) as app:
        result = app.handle("ping", {})
        assert_serving_ping_shape(
            result,
            expected_phase="serving",
            expected_restore_pending=False,
            expected_epoch=app.epoch,
            expected_socket=app.socket_path,
            expected_node_id=app.node_id,
            expected_owner="configured-owner",
        )
        assert result["identityMode"] == "oidc"
        assert result["identityIssuer"] == "https://issuer.example.test"


def test_serving_wire_refuses_unrelated_methods_during_restore_while_serving_shutdown() -> None:
    with running_serving_daemon(release_restore=False) as daemon:
        for method in UNRELATED_RESTORE_BLOCKED_METHODS:
            with pytest.raises(ipc_errors.DaemonRestoringError) as refused:
                daemon.ask(method, {})
            assert refused.value.code == ipc_errors.DAEMON_RESTORING

        reply = daemon.ask("shutdown", LEGACY_EXTENSION_PARAMS)
        assert_shutdown_shape(
            reply,
            expected_epoch=daemon.app.epoch,
            expected_state_dir=daemon.app.state_dir,
        )
        daemon.wait_exit()
        assert daemon.blocked.finished.is_set()
        assert not daemon.app._restore_done.is_set()


def test_serving_wire_shutdown_epoch_semantics_and_legacy_extensions() -> None:
    with running_serving_daemon(release_restore=True) as daemon:
        with pytest.raises(RequestPortError) as mismatch:
            daemon.ask("shutdown", {"expectedEpoch": "other-epoch"})
        assert mismatch.value.code == "DAEMON_EPOCH_MISMATCH"
        assert not daemon.app.stop_event.is_set()

        for invalid in INVALID_EXPECTED_EPOCHS:
            with pytest.raises(RequestPortError) as bad:
                daemon.ask("shutdown", {"expectedEpoch": invalid})
            assert bad.value.code == ipc_errors.INVALID_ARGUMENT
            assert not daemon.app.stop_event.is_set()

        assert daemon.ask("ping")["phase"] == "serving"

        reply = daemon.ask(
            "shutdown",
            {"expectedEpoch": daemon.app.epoch, **LEGACY_EXTENSION_PARAMS},
        )
        assert_shutdown_shape(
            reply,
            expected_epoch=daemon.app.epoch,
            expected_state_dir=daemon.app.state_dir,
        )
        daemon.wait_exit()


@pytest.mark.parametrize("method", RESTORE_LIGHT_METHODS)
@pytest.mark.parametrize("bad_params", NON_OBJECT_PARAMS)
def test_serving_wire_refuses_non_object_params(method: str, bad_params: Any) -> None:
    with running_serving_daemon(release_restore=True) as daemon:
        reply = daemon.raw_request(
            {"version": 1, "id": "bad-params", "method": method, "params": bad_params}
        )
        assert reply["error"]["code"] == ipc_errors.INVALID_ARGUMENT
        assert not daemon.app.stop_event.is_set()


def test_bootstrap_wire_ping_shutdown_epoch_and_extensions_parity() -> None:
    with open_bootstrap_wire() as running:
        ping = running.ask("ping", LEGACY_EXTENSION_PARAMS)
        assert_bootstrap_ping_shape(
            ping,
            expected_epoch=running.host.dispatcher.epoch,
            expected_socket=running.host.socket_path,
        )

        with pytest.raises(RequestPortError) as mismatch:
            running.ask("shutdown", {"expectedEpoch": "wrong-bootstrap-epoch"})
        assert mismatch.value.code == "DAEMON_EPOCH_MISMATCH"

        for invalid in INVALID_EXPECTED_EPOCHS:
            with pytest.raises(RequestPortError) as bad:
                running.ask("shutdown", {"expectedEpoch": invalid})
            assert bad.value.code == ipc_errors.INVALID_ARGUMENT

        assert running.ask("ping")["phase"] == "bootstrap"

        reply = running.ask(
            "shutdown",
            {"expectedEpoch": running.host.dispatcher.epoch, **LEGACY_EXTENSION_PARAMS},
        )
        assert_shutdown_shape(
            reply,
            expected_epoch=running.host.dispatcher.epoch,
            expected_state_dir=running.state,
        )
        assert running.wait_outcome() == "stop"
        assert not running.host.socket_path.exists()
        running.host.close()
        assert not (running.state / "bootstrap.json").exists()


@pytest.mark.parametrize("method", RESTORE_LIGHT_METHODS)
@pytest.mark.parametrize("bad_params", NON_OBJECT_PARAMS)
def test_bootstrap_wire_refuses_non_object_params(method: str, bad_params: Any) -> None:
    with open_bootstrap_wire() as running:
        reply = running.raw_request(
            {"version": 1, "id": "bad-boot", "method": method, "params": bad_params}
        )
        assert reply["error"]["code"] == ipc_errors.INVALID_ARGUMENT
        assert running.ask("ping")["phase"] == "bootstrap"


def test_bootstrap_wire_preserves_peer_admission_and_method_refusals() -> None:
    foreign_uid = os.geteuid() + 1
    with open_bootstrap_wire(
        peer_view=lambda peer: replace(peer, uid=foreign_uid)
    ) as foreign:
        with pytest.raises(ipc_errors.DaemonDisconnectedError):
            foreign.ask("ping", {})
        with pytest.raises(ipc_errors.DaemonDisconnectedError):
            foreign.ask("shutdown", {})
        assert foreign.host.rejected_peers == 2

    with open_bootstrap_wire(
        peer_view=lambda peer: replace(peer, uid=None, uid_unreadable=True)
    ) as unreadable:
        with pytest.raises(ipc_errors.DaemonDisconnectedError):
            unreadable.ask("ping", {})
        assert unreadable.host.rejected_peers == 1

    with open_bootstrap_wire(
        peer_view=lambda peer: replace(peer, uid=foreign_uid, same_user_enforced=True)
    ) as enforced:
        assert enforced.ask("ping", {})["phase"] == "bootstrap"
        with pytest.raises(RequestPortError) as account_req:
            enforced.ask("agent.list", {})
        assert account_req.value.code == "ACCOUNT_REQUIRED"
        with pytest.raises(RequestPortError) as unknown:
            enforced.ask("no.such.method", {})
        assert unknown.value.code == ipc_errors.METHOD_NOT_FOUND
        assert enforced.host.rejected_peers == 0
