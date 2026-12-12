# Decision record:
# - Counterpart RED tests for declaring ping and shutdown as exact IPC-only
#   MethodSpecs with handler-owned params, retiring inline legacy router
#   branches, and placing early registry dispatch ahead of restore blocking
#   and business-object assertions.
# - Deliberately avoids total registry/router/baseline count pins so parallel
#   migration slices can land independently.
"""Counterpart RED contract tests for declaring ping and shutdown."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from mobe.core.app.application.onboarding.bootstrap import (
    dispatcher as bootstrap_dispatcher,
)
from mobe.core.edge.api.ipc import router as ipc_router
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY, MIGRATED_METHODS
from mobe.core.edge.api.request_catalog.daemon.catalog import daemon_catalog_handler
from mobe.core.edge.api.request_catalog.migration import ROUTER_ONLY_METHODS
from mobe.core.edge.api.request_catalog.registry import MethodRegistry
from mobe.kernel import DaemonRequestError, ipc_errors

from .support import (
    INVALID_EXPECTED_EPOCHS,
    LEGACY_EXTENSION_PARAMS,
    MinimalRestoreRouter,
    NON_OBJECT_PARAMS,
    RESTORE_LIGHT_METHODS,
    UNRELATED_RESTORE_BLOCKED_METHODS,
    assert_bootstrap_ping_shape,
    assert_serving_ping_shape,
    assert_shutdown_shape,
    isolated_app_context,
    open_bootstrap_dispatcher,
    open_bootstrap_wire,
)

ROOT = Path(__file__).resolve().parents[6]


def _binding(method: str):
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None, f"{method} is not registered in METHOD_REGISTRY"
    return binding


def test_ping_and_shutdown_enter_registry_migration_and_leave_legacy_ledgers() -> None:
    expected = set(RESTORE_LIGHT_METHODS)
    assert expected <= set(METHOD_REGISTRY.names)
    assert expected <= MIGRATED_METHODS
    assert expected.isdisjoint(ROUTER_ONLY_METHODS)
    assert bootstrap_dispatcher._is_served("ping") is True
    assert bootstrap_dispatcher._is_served("shutdown") is False

    legacy_baseline = json.loads(
        (ROOT / "scripts/ci/legacy-method-baseline.json").read_text(encoding="utf-8")
    )
    assert expected.isdisjoint(legacy_baseline["methods"])

    architecture_findings = json.loads(
        (ROOT / "scripts/ci/daemon-request-architecture-baseline.json").read_text(
            encoding="utf-8"
        )
    )["findings"]
    undeclared_subjects = [
        row["subject"]
        for row in architecture_findings
        if row["kind"] == "undeclared-method"
    ]
    assert not any(
        subject.endswith((":ping", ":shutdown")) for subject in undeclared_subjects
    )


@pytest.mark.parametrize("method", RESTORE_LIGHT_METHODS)
def test_declarations_are_ipc_only_with_handler_owned_params(method: str) -> None:
    spec = _binding(method).spec
    is_shutdown = method == "shutdown"
    assert spec.mode == "unary"
    assert spec.http_exposed is False
    assert spec.http_binding is None
    assert spec.ipc_param_validation == "handler"
    assert spec.confirmation == "none"
    assert spec.mutates is is_shutdown
    assert spec.retry == ("never" if is_shutdown else "safe")
    if spec.idempotency is not None:
        assert spec.idempotency.mode == spec.retry
    assert "local-operator" in spec.audience
    assert set(spec.audience) <= {"local-operator", "internal"}
    assert spec.params_schema["type"] == "object"
    assert set(spec.params_schema.get("required", ())) == set()
    assert spec.params_schema.get("additionalProperties") is not False
    assert spec.result_schema["type"] == "object"

    declared_errors = {error.code for error in spec.errors}
    assert {ipc_errors.INVALID_ARGUMENT, ipc_errors.DAEMON_ERROR} <= declared_errors
    if is_shutdown:
        assert "expectedEpoch" in spec.params_schema["properties"]
        assert "DAEMON_EPOCH_MISMATCH" in declared_errors


def test_open_legacy_params_validate_for_ping_and_shutdown() -> None:
    ping_validator = Draft202012Validator(_binding("ping").spec.params_schema)
    assert ping_validator.is_valid({})
    assert ping_validator.is_valid(LEGACY_EXTENSION_PARAMS)

    shutdown_validator = Draft202012Validator(_binding("shutdown").spec.params_schema)
    assert shutdown_validator.is_valid({})
    assert shutdown_validator.is_valid({"expectedEpoch": "epoch-1"})
    assert shutdown_validator.is_valid(
        {"expectedEpoch": "epoch-1", **LEGACY_EXTENSION_PARAMS}
    )


def test_serving_and_bootstrap_catalogs_project_ping_and_shutdown_as_ipc_only() -> None:
    with isolated_app_context() as app:
        serving_entries = {
            entry["name"]: entry
            for entry in daemon_catalog_handler(app, {})["methods"]
        }
        for method in RESTORE_LIGHT_METHODS:
            assert method in serving_entries
            entry = serving_entries[method]
            assert entry["declared"] is True
            assert entry["httpExposed"] is False
            assert entry["httpBinding"] is None
            assert entry["state"] == "disabled"
            assert entry["callable"] is False
            assert entry["reason"] is None
            assert entry["ipcParamValidation"] == "handler"

    with open_bootstrap_dispatcher() as (dispatcher, _home, _state):
        bootstrap_entries = {
            entry["name"]: entry
            for entry in dispatcher.call("daemon.catalog")["methods"]
        }
        for method in RESTORE_LIGHT_METHODS:
            assert method in bootstrap_entries
            entry = bootstrap_entries[method]
            assert entry["declared"] is True
            assert entry["httpExposed"] is False
            assert entry["httpBinding"] is None
            assert entry["state"] == "disabled"
            assert entry["callable"] is False
            assert entry["reason"] is None
            assert entry["ipcParamValidation"] == "handler"


@pytest.mark.parametrize(
    ("restoring", "reconciled", "expected_phase", "expected_pending"),
    [
        (True, False, "restoring", True),
        (False, False, "serving", False),
        (False, True, "reconciled", False),
    ],
)
def test_registry_invoke_ping_validates_serving_phases_and_legacy_extensions(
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

        result = METHOD_REGISTRY.invoke(app, "ping", dict(LEGACY_EXTENSION_PARAMS))
        assert_serving_ping_shape(
            result,
            expected_phase=expected_phase,
            expected_restore_pending=expected_pending,
            expected_epoch=app.epoch,
            expected_socket=app.socket_path,
            expected_node_id=app.node_id,
            expected_owner=app.owner,
        )


def test_registry_ping_schema_accepts_populated_identity_and_bootstrap_same_name_result() -> None:
    spec = _binding("ping").spec
    validator = Draft202012Validator(spec.result_schema)

    with isolated_app_context(
        owner="oidc-owner",
        identity_settings={
            "owner": "oidc-owner",
            "identityMode": "oidc",
            "identityIssuer": "https://issuer.example.test",
        },
        poison_heavy_state=True,
    ) as app:
        serving = METHOD_REGISTRY.invoke(app, "ping", {})
        validator.validate(serving)
        assert serving["identityMode"] == "oidc"
        assert serving["identityIssuer"] == "https://issuer.example.test"

    with open_bootstrap_wire() as running:
        bootstrap_ping = running.ask("ping", LEGACY_EXTENSION_PARAMS)
        assert_bootstrap_ping_shape(
            bootstrap_ping,
            expected_epoch=running.host.dispatcher.epoch,
            expected_socket=running.host.socket_path,
        )
        validator.validate(bootstrap_ping)


def test_registry_invoke_shutdown_validates_serving_and_bootstrap_same_name_results() -> None:
    spec = _binding("shutdown").spec
    validator = Draft202012Validator(spec.result_schema)

    with isolated_app_context() as app:
        stops: list[str] = []
        app._request_stop = lambda source, sig=None: stops.append(source)  # type: ignore[method-assign]
        result = METHOD_REGISTRY.invoke(
            app,
            "shutdown",
            {"expectedEpoch": app.epoch, **LEGACY_EXTENSION_PARAMS},
        )
        assert_shutdown_shape(
            result,
            expected_epoch=app.epoch,
            expected_state_dir=app.state_dir,
        )
        validator.validate(result)
        assert stops == ["ipc-shutdown"]

    with open_bootstrap_wire() as running:
        bootstrap_shutdown = running.ask(
            "shutdown",
            {"expectedEpoch": running.host.dispatcher.epoch},
        )
        assert_shutdown_shape(
            bootstrap_shutdown,
            expected_epoch=running.host.dispatcher.epoch,
            expected_state_dir=running.state,
        )
        validator.validate(bootstrap_shutdown)
        assert running.wait_outcome() == "stop"


def test_registry_invoke_shutdown_preserves_epoch_mismatch_and_invalid_type_codes() -> None:
    with isolated_app_context() as app:
        stops: list[str] = []
        app._request_stop = lambda source, sig=None: stops.append(source)  # type: ignore[method-assign]

        with pytest.raises(DaemonRequestError) as mismatch:
            METHOD_REGISTRY.invoke(app, "shutdown", {"expectedEpoch": "wrong-epoch"})
        assert mismatch.value.code == "DAEMON_EPOCH_MISMATCH"
        assert mismatch.value.data is None
        assert stops == []

        for invalid in INVALID_EXPECTED_EPOCHS:
            with pytest.raises(DaemonRequestError) as bad:
                METHOD_REGISTRY.invoke(app, "shutdown", {"expectedEpoch": invalid})
            assert bad.value.code == ipc_errors.INVALID_ARGUMENT
            assert bad.value.data is None
        assert stops == []


@pytest.mark.parametrize("method", RESTORE_LIGHT_METHODS)
@pytest.mark.parametrize("bad_params", NON_OBJECT_PARAMS)
def test_registry_invoke_refuses_non_object_params(method: str, bad_params: Any) -> None:
    with isolated_app_context() as app:
        with pytest.raises(DaemonRequestError) as caught:
            METHOD_REGISTRY.invoke(app, method, bad_params)
        assert caught.value.code == ipc_errors.INVALID_ARGUMENT


@pytest.mark.parametrize("method", RESTORE_LIGHT_METHODS)
def test_registry_refuses_undeclared_top_level_result_without_marker_leak(
    method: str,
) -> None:
    spec = _binding(method).spec
    validator = Draft202012Validator(spec.result_schema)
    marker = "injected-restore-light-marker-9a4c"
    with isolated_app_context() as app:
        if method == "ping":
            valid = app.handle("ping", {})
        else:
            app._request_stop = lambda source, sig=None: None  # type: ignore[method-assign]
            app._inbox = object()  # type: ignore[assignment]
            app._harnesses = object()  # type: ignore[assignment]
            app._presence = object()  # type: ignore[assignment]
            valid = app.handle("shutdown", {})
    mutated = {**valid, "unexpectedTopLevel": marker}
    assert not validator.is_valid(mutated)
    isolated = MethodRegistry.from_bindings(
        ((spec, lambda _app, _params, **_: mutated),)
    )
    with pytest.raises(DaemonRequestError) as caught:
        isolated.invoke(object(), method, {})
    assert caught.value.code == ipc_errors.DAEMON_ERROR
    assert marker not in str(caught.value)


def test_router_places_restore_light_registry_dispatch_before_restore_blocking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, dict[str, Any], str | None]] = []

    class _SpyRegistry:
        def __contains__(self, name: str) -> bool:
            return name in ipc_router._RESTORE_GATE_LIGHT_METHODS

        def invoke(
            self,
            app: Any,
            method: str,
            params: dict[str, Any],
            *,
            trusted_message_origin: str | None = None,
        ) -> dict[str, Any]:
            del app
            seen.append((method, dict(params), trusted_message_origin))
            return {"intercepted": method}

    monkeypatch.setattr(ipc_router, "METHOD_REGISTRY", _SpyRegistry())
    router = MinimalRestoreRouter(restoring=True)

    for method in ("ping", "shutdown", "daemon.catalog"):
        assert router.handle(method, {}, _trusted_message_origin="ipc") == {
            "intercepted": method
        }
    assert [row[0] for row in seen] == ["ping", "shutdown", "daemon.catalog"]

    for blocked_method in UNRELATED_RESTORE_BLOCKED_METHODS:
        with pytest.raises(ipc_errors.DaemonRestoringError) as caught:
            router.handle(blocked_method, {})
        assert caught.value.code == ipc_errors.DAEMON_RESTORING
    assert len(seen) == 3


def test_router_retires_inline_ping_and_shutdown_branches_and_keeps_stats() -> None:
    source = inspect.getsource(ipc_router._IpcDispatchMixin.handle)
    assert 'if method == "ping":' not in source
    assert 'if method == "shutdown":' not in source
    assert 'method != "shutdown"' not in source
    assert {"ping", "shutdown", "daemon.catalog"} <= ipc_router._RESTORE_GATE_LIGHT_METHODS
    assert {"ping", "shutdown"} <= ipc_router._IPC_STATS_METHODS
    registry_pos = source.find("METHOD_REGISTRY.invoke")
    restore_pos = source.find("DaemonRestoringError")
    assert registry_pos != -1 and restore_pos != -1 and registry_pos < restore_pos
