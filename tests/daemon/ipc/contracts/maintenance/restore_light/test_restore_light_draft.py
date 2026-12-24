# Decision record:
# - Standalone verification suite for the restore_light catalog module.
# - Builds an isolated MethodRegistry from RESTORE_LIGHT_BINDINGS and checks
#   both declarations and unique callbacks (_handle_ping, _handle_shutdown)
#   against real DaemonApplication, DatabaseHealth, forwarding, Zenoh session,
#   and bootstrap wire outputs without modifying the serving registry or router.
# - Verifies the open-diagnostic validation boundary: additional nested keys
#   in storageHealth, zenoh.session, zenoh.isolation, and forwarding pass
#   while top-level ping/shutdown keys and zenoh's own keys stay closed.
"""Standalone contract and producer verification for restore_light declarations."""

from __future__ import annotations

import sqlite3
from types import MappingProxyType, SimpleNamespace
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from mobe.core.app.lifecycle.health.database import DatabaseHealth
from mobe.core.edge.api.ipc.protocol.catalog import spec_phase_caller_allows
from mobe.core.edge.api.request_catalog.registry import MethodRegistry
from mobe.core.edge.api.request_catalog.restore_light import (
    PING_SPEC,
    RESTORE_LIGHT_BINDINGS,
    RESTORE_LIGHT_SPECS,
    SHUTDOWN_SPEC,
    _handle_ping,
    _handle_shutdown,
)
from mobe.core.edge.services.forwarding.controller import parse_connection_telemetry
from mobe.kernel import (
    DaemonRequestError,
    export_catalog,
    export_openapi,
    ipc_errors,
    validate_method_specs,
)

from tests.support.application_port.daemon import FakeDaemonPort

from .support import (
    INVALID_EXPECTED_EPOCHS,
    LEGACY_EXTENSION_PARAMS,
    MinimalRestoreRouter,
    NON_OBJECT_PARAMS,
    RESTORE_LIGHT_METHODS,
    assert_bootstrap_ping_shape,
    assert_serving_ping_shape,
    assert_shutdown_shape,
    isolated_app_context,
    open_bootstrap_wire,
    running_serving_daemon,
)


def _standalone_registry() -> MethodRegistry:
    registry = MethodRegistry.from_bindings(RESTORE_LIGHT_BINDINGS)
    registry.verify()
    return registry


def test_standalone_registry_metaschema_catalog_and_openapi_exports() -> None:
    validate_method_specs(RESTORE_LIGHT_SPECS, metaschema=True)
    registry = _standalone_registry()
    assert registry.names == ("ping", "shutdown")
    assert [(spec.name, handler.__name__) for spec, handler in RESTORE_LIGHT_BINDINGS] == [
        ("ping", "_handle_ping"),
        ("shutdown", "_handle_shutdown"),
    ]

    catalog = export_catalog(RESTORE_LIGHT_SPECS, metaschema=True)
    entries = {entry["name"]: entry for entry in catalog["methods"]}
    assert set(entries) == set(RESTORE_LIGHT_METHODS)
    for method in RESTORE_LIGHT_METHODS:
        entry = entries[method]
        assert entry["httpExposed"] is False
        assert entry["httpBinding"] is None
        assert entry["ipcParamValidation"] == "handler"
        assert entry["mode"] == "unary"
        assert entry["confirmation"] == "none"

    openapi = export_openapi(RESTORE_LIGHT_SPECS)
    assert openapi["paths"] == {}
    assert [row["name"] for row in openapi["x-mobe-methods"]] == ["ping", "shutdown"]

    assert PING_SPEC.phase_caller is None
    assert SHUTDOWN_SPEC.phase_caller is None
    assert spec_phase_caller_allows(PING_SPEC, "serving", "local-gui") is True
    assert spec_phase_caller_allows(PING_SPEC, "bootstrap", "local-bootstrap") is True
    assert spec_phase_caller_allows(SHUTDOWN_SPEC, "serving", "local-operator") is True


def test_catalog_probe_samples_the_same_live_readiness_inputs_without_changing_default_ping() -> None:
    app: Any = MinimalRestoreRouter(restoring=False, epoch="epoch-probe")
    registry = _standalone_registry()
    assert "catalogReadiness" not in registry.invoke(app, "ping", {})
    app.has_onboarding_host = True
    app.inbox_service_ready = True
    probe = registry.invoke(app, "ping", {"catalogReadiness": True})
    assert probe["catalogReadiness"] == {"onboarding": True, "inbox-service": True, "lark-service": False}
    app.inbox_service_ready = False
    assert not registry.invoke(app, "ping", {"catalogReadiness": True})["catalogReadiness"]["inbox-service"]


def test_catalog_probe_does_not_read_optional_diagnostics() -> None:
    app: Any = MinimalRestoreRouter(restoring=False, epoch="epoch-probe")
    registry = _standalone_registry()
    ordinary = registry.invoke(app, "ping", {})
    assert {"storageHealth", "zenoh", "forwarding"} <= ordinary.keys()

    def unexpected():
        raise AssertionError("catalog probe requested diagnostics")

    app._forwarding_status_json = app._storage_health_status = app._zenoh_session_status = unexpected
    probe = registry.invoke(app, "ping", {"catalogReadiness": True})
    assert probe["epoch"] == ordinary["epoch"]
    assert probe["phase"] == ordinary["phase"]
    assert {"storageHealth", "zenoh", "forwarding"}.isdisjoint(probe)


def test_callbacks_preserve_call_signatures_and_shallow_copy_semantics() -> None:
    ping_calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    shutdown_received: list[Any] = []

    class _SpyApp(FakeDaemonPort):
        def read_daemon_ping(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            ping_calls.append((args, kwargs))
            return {"probe": True}

        def request_daemon_shutdown(self, params: Any) -> dict[str, Any]:
            shutdown_received.append(params)
            params["mutatedInside"] = True
            return {"ok": True}

    spy = _SpyApp()
    assert (
        _handle_ping(spy, LEGACY_EXTENSION_PARAMS, trusted_message_origin="ipc")
        == {"probe": True}
    )
    assert ping_calls == [((), {})]

    caller_params = MappingProxyType(
        {"expectedEpoch": "epoch-copy", **LEGACY_EXTENSION_PARAMS}
    )
    assert (
        _handle_shutdown(spy, caller_params, trusted_message_origin="ipc")
        == {"ok": True}
    )
    assert len(shutdown_received) == 1
    received = shutdown_received[0]
    assert type(received) is dict
    assert received["expectedEpoch"] == "epoch-copy"
    assert received["waitSeconds"] == LEGACY_EXTENSION_PARAMS["waitSeconds"]
    assert "mutatedInside" not in caller_params


@pytest.mark.parametrize("method", RESTORE_LIGHT_METHODS)
def test_standalone_spec_metadata_matches_ipc_only_contract(method: str) -> None:
    registry = _standalone_registry()
    binding = registry.get(method)
    assert binding is not None
    spec = binding.spec
    is_shutdown = method == "shutdown"

    assert spec.mode == "unary"
    assert spec.http_exposed is False
    assert spec.http_binding is None
    assert spec.ipc_param_validation == "handler"
    assert spec.confirmation == "none"
    assert spec.mutates is is_shutdown
    assert spec.retry == ("never" if is_shutdown else "safe")
    assert spec.idempotency is not None
    assert spec.idempotency.mode == spec.retry
    assert spec.audience == ("local-operator",)
    assert spec.params_schema["type"] == "object"
    assert set(spec.params_schema.get("required", ())) == set()
    assert spec.params_schema.get("additionalProperties") is not False
    assert spec.result_schema["type"] == "object"
    assert spec.result_schema["additionalProperties"] is False

    declared_errors = {error.code for error in spec.errors}
    assert {ipc_errors.INVALID_ARGUMENT, ipc_errors.DAEMON_ERROR} <= declared_errors
    if is_shutdown:
        assert "expectedEpoch" in spec.params_schema["properties"]
        assert "DAEMON_EPOCH_MISMATCH" in declared_errors

    params_validator = Draft202012Validator(spec.params_schema)
    assert params_validator.is_valid({})
    assert params_validator.is_valid(LEGACY_EXTENSION_PARAMS)
    if is_shutdown:
        assert params_validator.is_valid({"expectedEpoch": "epoch-1"})
        assert params_validator.is_valid(
            {"expectedEpoch": "epoch-1", **LEGACY_EXTENSION_PARAMS}
        )


@pytest.mark.parametrize(
    ("restoring", "reconciled", "expected_phase", "expected_pending"),
    [
        (True, False, "restoring", True),
        (False, False, "serving", False),
        (False, True, "reconciled", False),
    ],
)
def test_standalone_ping_validates_isolated_app_and_minimal_router_phases(
    restoring: bool,
    reconciled: bool,
    expected_phase: str,
    expected_pending: bool,
) -> None:
    registry = _standalone_registry()
    with isolated_app_context(poison_heavy_state=True) as app:
        if restoring:
            app._restore_done.clear()
        else:
            app._restore_done.set()
        if reconciled:
            app._readiness_first_round.set()
        else:
            app._readiness_first_round.clear()

        result = registry.invoke(app, "ping", dict(LEGACY_EXTENSION_PARAMS))
        assert_serving_ping_shape(
            result,
            expected_phase=expected_phase,
            expected_restore_pending=expected_pending,
            expected_epoch=app.epoch,
            expected_socket=app.socket_path,
            expected_node_id=app.node_id,
            expected_owner=app.owner,
        )

    minimal = MinimalRestoreRouter(restoring=restoring, epoch="epoch-draft")
    if reconciled:
        minimal._readiness_first_round.set()
    minimal_result = registry.invoke(minimal, "ping", {})
    assert_serving_ping_shape(
        minimal_result,
        expected_phase=expected_phase,
        expected_restore_pending=expected_pending,
        expected_epoch="epoch-draft",
        expected_socket=minimal.socket_path,
        expected_node_id=minimal.node_id,
        expected_owner=minimal.owner,
    )


def test_standalone_ping_validates_live_serving_daemon_and_populated_identity() -> None:
    registry = _standalone_registry()
    validator = Draft202012Validator(PING_SPEC.result_schema)

    with running_serving_daemon(release_restore=False) as daemon:
        restoring_ping = registry.invoke(daemon.app, "ping", LEGACY_EXTENSION_PARAMS)
        assert restoring_ping["phase"] == "restoring"
        assert restoring_ping["storageHealth"]["schemaVersion"] == 1
        assert restoring_ping["storageHealth"]["healthy"] is False
        assert restoring_ping["storageHealth"]["failures"]
        validator.validate(restoring_ping)

        daemon.blocked.release.set()
        assert daemon.app._restore_done.wait(3.0)
        serving_ping = registry.invoke(daemon.app, "ping", {})
        assert serving_ping["phase"] == "serving"
        validator.validate(serving_ping)

        daemon.app._readiness_first_round.set()
        reconciled_ping = registry.invoke(daemon.app, "ping", {})
        assert reconciled_ping["phase"] == "reconciled"
        validator.validate(reconciled_ping)

    with isolated_app_context(
        owner="oidc-owner",
        identity_settings={
            "owner": "oidc-owner",
            "identityMode": "oidc",
            "identityIssuer": "https://issuer.example.test",
        },
        poison_heavy_state=True,
    ) as app:
        result = registry.invoke(app, "ping", {})
        assert result["identityMode"] == "oidc"
        assert result["identityIssuer"] == "https://issuer.example.test"


def test_standalone_ping_validates_real_diagnostic_subprojection_variants() -> None:
    registry = _standalone_registry()
    with isolated_app_context() as app:
        for db_name in ("agents.sqlite3", "inbox.sqlite3", "pac-graph.sqlite3"):
            connection = sqlite3.connect(app.state_dir / db_name)
            connection.execute("CREATE TABLE IF NOT EXISTS probe (id INTEGER)")
            connection.commit()
            connection.close()

        health = DatabaseHealth(
            app.state_dir,
            epoch=app.epoch,
            databases=("agents.sqlite3", "inbox.sqlite3", "pac-graph.sqlite3"),
            log=lambda *args, **kwargs: None,
            diagnostics=lambda: {
                "maintenance": {"stalled": True, "phase": "tick", "stalledSeconds": 4.5},
                "maintenanceWatchdogLoaded": True,
                "maintenanceWatchdogRunning": True,
                "restorePending": False,
                "orphanWriteBytes": 2048,
            },
        )
        health.check()
        app._database_health = health
        app.network_isolated = True
        app._status_refresh.record_observation(
            "daemon-status",
            {
                "zenohSession": {
                    "state": "open",
                    "closed": False,
                    "rebuilding": False,
                    "rebuildingSinceMs": None,
                    "degraded": False,
                    "recoveryAttempts": 1,
                    "recoveryLastError": None,
                    "generation": 2,
                    "counters": {"zenoh_link_delete": 0},
                }
            },
        )
        app._exposure_store.set(
            {
                "port": 18080,
                "target": "tcp:127.0.0.1:18080",
                "proxyProtocol": "none",
                "kind": "model-gateway",
            }
        )
        app._forwarding_unavailable = "sidecar binary not installed"
        off_result = registry.invoke(app, "ping", {})
        assert off_result["storageHealth"]["healthy"] is True
        assert off_result["zenoh"]["isolated"] is True
        assert off_result["zenoh"]["session"]["state"] == "open"
        assert off_result["forwarding"]["unavailable"] == "sidecar binary not installed"
        assert len(off_result["forwarding"]["exposures"]) == 1

        parsed_telemetry = parse_connection_telemetry(
            {
                "ringCapacity": 8,
                "slots": [
                    {
                        "peer": "peer-alpha",
                        "mapPort": 40001,
                        "slot": "slot-0",
                        "closedCount": 1,
                        "errorCounts": {"eof": 1},
                        "recent": [
                            {
                                "peer": "peer-alpha",
                                "mapPort": 40001,
                                "slot": "slot-0",
                                "bytesIn": 128,
                                "bytesOut": 256,
                                "durationMs": 42,
                                "closeSide": "peer",
                                "errors": {"in": "eof", "out": "eof"},
                            }
                        ],
                        "dialFailureCount": 1,
                        "dialAttempts": 2,
                        "dialFailures": 1,
                        "dialFailureReasons": {
                            "timeout": 1,
                            "refused": 0,
                            "neterr": 0,
                            "other": 0,
                        },
                        "splicesEstablished": 1,
                        "closeReasons": {"eof": 1},
                        "lastDialAtMs": 1_700_000_000_000,
                        "lastDialError": "timeout",
                    }
                ],
            }
        )
        assert parsed_telemetry is not None

        app._forwarding_unavailable = None
        app._forwarding_effective = ("tcp/127.0.0.1:40001",)
        app._forwarding_dialed = ("tcp/127.0.0.1:40001",)
        app._forwarding_discovery = SimpleNamespace(
            slot_mode=True,
            close=lambda: None,
            slot_locators=lambda: {0: "tcp/127.0.0.1:40001"},
            last_poll={
                "atMs": 1_700_000_000_123,
                "ok": True,
                "error": None,
                "peersReported": True,
                "peers": {"peer-alpha": "tcp/127.0.0.1:40001"},
                "derpMapURL": "https://derp.example.test/map",
                "derpMapSource": "config",
                "connectionTelemetry": parsed_telemetry,
            },
        )
        active_result = registry.invoke(app, "ping", {})
        assert active_result["forwarding"]["state"] == "running"
        assert active_result["forwarding"]["restartRequired"] is False
        assert active_result["forwarding"]["peers"][0]["dialed"] is True
        assert active_result["forwarding"]["slots"]["poolSize"] >= 0
        assert active_result["forwarding"]["connectionTelemetry"]["ringCapacity"] == 8

        app._forwarding_discovery = SimpleNamespace(
            slot_mode=False,
            close=lambda: None,
            last_poll=None,
        )
        no_poll_result = registry.invoke(app, "ping", {})
        assert "connectionTelemetry" not in no_poll_result["forwarding"]

        error_health = DatabaseHealth(
            app.state_dir,
            epoch=app.epoch,
            databases=("agents.sqlite3",),
            log=lambda *args, **kwargs: None,
            diagnostics=lambda: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        error_health.check()
        app._database_health = error_health
        diag_err_result = registry.invoke(app, "ping", {})
        assert diag_err_result["storageHealth"]["runtime"] == {
            "diagnosticsError": "RuntimeError"
        }


def test_standalone_ping_allows_additional_nested_diagnostic_keys_only() -> None:
    with isolated_app_context() as app:
        valid = app.handle("ping", {})

    extended = {
        **valid,
        "storageHealth": {
            **valid["storageHealth"],
            "futureStorageMetric": {"walPages": 12},
        },
        "zenoh": {
            **valid["zenoh"],
            "session": {
                **valid["zenoh"]["session"],
                "futureSessionProbe": "healthy-v2",
            },
            "isolation": {
                **valid["zenoh"]["isolation"],
                "futureIsolationCheck": True,
            },
        },
        "forwarding": {
            **valid["forwarding"],
            "futureTelemetryCounter": [1, 2, 3],
        },
    }
    isolated = MethodRegistry.from_bindings(((PING_SPEC, lambda _a, _p, **_: extended),))
    result = isolated.invoke(object(), "ping", {})
    assert result["storageHealth"]["futureStorageMetric"] == {"walPages": 12}
    assert result["zenoh"]["session"]["futureSessionProbe"] == "healthy-v2"
    assert result["zenoh"]["isolation"]["futureIsolationCheck"] is True
    assert result["forwarding"]["futureTelemetryCounter"] == [1, 2, 3]


@pytest.mark.parametrize(
    "mutator",
    [
        lambda valid: {**valid, "zenoh": {**valid["zenoh"], "listen": [123]}},
        lambda valid: {**valid, "zenoh": {**valid["zenoh"], "connect": "tcp/127.0.0.1:7447"}},
        lambda valid: {**valid, "zenoh": {**valid["zenoh"], "isolated": "yes"}},
        lambda valid: {**valid, "zenoh": {**valid["zenoh"], "session": "not-an-object"}},
        lambda valid: {**valid, "zenoh": {**valid["zenoh"], "isolation": []}},
        lambda valid: {**valid, "storageHealth": "not-an-object"},
        lambda valid: {**valid, "forwarding": []},
    ],
)
def test_standalone_ping_rejects_malformed_stable_and_object_fields(
    mutator: Any,
) -> None:
    with isolated_app_context() as app:
        valid = app.handle("ping", {})
    broken = mutator(valid)
    isolated = MethodRegistry.from_bindings(((PING_SPEC, lambda _a, _p, **_: broken),))
    with pytest.raises(DaemonRequestError) as caught:
        isolated.invoke(object(), "ping", {})
    assert caught.value.code == ipc_errors.DAEMON_ERROR


def test_standalone_shutdown_and_bootstrap_same_name_parity_and_errors() -> None:
    registry = _standalone_registry()
    ping_validator = Draft202012Validator(PING_SPEC.result_schema)
    shutdown_validator = Draft202012Validator(SHUTDOWN_SPEC.result_schema)

    with isolated_app_context() as app:
        stops: list[str] = []
        app._request_stop = lambda source, sig=None: stops.append(source)  # type: ignore[method-assign]

        with pytest.raises(DaemonRequestError) as mismatch:
            registry.invoke(app, "shutdown", {"expectedEpoch": "wrong-epoch"})
        assert mismatch.value.code == "DAEMON_EPOCH_MISMATCH"
        assert mismatch.value.data is None
        assert stops == []

        for invalid in INVALID_EXPECTED_EPOCHS:
            with pytest.raises(DaemonRequestError) as bad:
                registry.invoke(app, "shutdown", {"expectedEpoch": invalid})
            assert bad.value.code == ipc_errors.INVALID_ARGUMENT
            assert bad.value.data is None
        assert stops == []

        result = registry.invoke(
            app,
            "shutdown",
            {"expectedEpoch": app.epoch, **LEGACY_EXTENSION_PARAMS},
        )
        assert_shutdown_shape(
            result,
            expected_epoch=app.epoch,
            expected_state_dir=app.state_dir,
        )
        shutdown_validator.validate(result)
        assert stops == ["ipc-shutdown"]

    with open_bootstrap_wire() as running:
        bootstrap_ping = running.ask("ping", LEGACY_EXTENSION_PARAMS)
        assert_bootstrap_ping_shape(
            bootstrap_ping,
            expected_epoch=running.host.dispatcher.epoch,
            expected_socket=running.host.socket_path,
        )
        ping_validator.validate(bootstrap_ping)

        bootstrap_shutdown = running.ask(
            "shutdown",
            {"expectedEpoch": running.host.dispatcher.epoch, **LEGACY_EXTENSION_PARAMS},
        )
        assert_shutdown_shape(
            bootstrap_shutdown,
            expected_epoch=running.host.dispatcher.epoch,
            expected_state_dir=running.state,
        )
        shutdown_validator.validate(bootstrap_shutdown)
        assert running.wait_outcome() == "stop"


@pytest.mark.parametrize("method", RESTORE_LIGHT_METHODS)
@pytest.mark.parametrize("bad_params", NON_OBJECT_PARAMS)
def test_standalone_registry_refuses_non_object_params(
    method: str,
    bad_params: Any,
) -> None:
    registry = _standalone_registry()
    with isolated_app_context() as app:
        with pytest.raises(DaemonRequestError) as caught:
            registry.invoke(app, method, bad_params)
        assert caught.value.code == ipc_errors.INVALID_ARGUMENT


@pytest.mark.parametrize("method", RESTORE_LIGHT_METHODS)
def test_standalone_registry_refuses_undeclared_closed_fields_without_leak(
    method: str,
) -> None:
    spec = PING_SPEC if method == "ping" else SHUTDOWN_SPEC
    marker = "draft-restore-light-leak-check-7f2a"
    with isolated_app_context() as app:
        if method == "ping":
            valid = app.handle("ping", {})
        else:
            app._request_stop = lambda source, sig=None: None  # type: ignore[method-assign]
            valid = app.request_daemon_shutdown({})

    mutated = {**valid, "unexpectedTopLevel": marker}
    isolated = MethodRegistry.from_bindings(((spec, lambda _a, _p, **_: mutated),))
    with pytest.raises(DaemonRequestError) as caught:
        isolated.invoke(object(), method, {})
    assert caught.value.code == ipc_errors.DAEMON_ERROR
    assert marker not in str(caught.value)

    if method == "ping":
        zenoh_mutated = {
            **valid,
            "zenoh": {**valid["zenoh"], "unexpectedZenohField": marker},
        }
        zenoh_isolated = MethodRegistry.from_bindings(
            ((spec, lambda _a, _p, **_: zenoh_mutated),)
        )
        with pytest.raises(DaemonRequestError) as zenoh_caught:
            zenoh_isolated.invoke(object(), method, {})
        assert zenoh_caught.value.code == ipc_errors.DAEMON_ERROR
        assert marker not in str(zenoh_caught.value)
