"""B6a registry declaration, param-ownership, result-rejection and router-retirement pins."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from mobe.core.domain.cells.user_agent import admin as user_agent_admin
from mobe.core.edge.api.ipc import router as ipc_router
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY, MIGRATED_METHODS
from mobe.core.edge.api.request_catalog.maintenance import MAINTENANCE_BINDINGS
from mobe.core.edge.api.request_catalog.maintenance.controls import (
    BINDINGS as CONTROL_BINDINGS,
)
from mobe.core.edge.api.request_catalog.migration import ROUTER_ONLY_METHODS
from mobe.core.edge.api.request_catalog.registry import export_catalog
from mobe.kernel import DaemonRequestError, ipc_errors

from .support import (
    ACCEPTED_REASON,
    AUTOUPDATE_TRIGGER_ERRORS,
    CONTROL_METHODS,
    DOWN_PARAM_FIELDS,
    DOWN_STOP_ERRORS,
    REJECTED_REASON,
    ProxyApp,
    params_for,
    result_for,
    scheduler_status,
)

ROOT = Path(__file__).resolve().parents[6]


def _binding(method: str):
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None, method
    return binding


def test_control_bindings_export_without_http_exposure() -> None:
    document = export_catalog(tuple(_binding(method).spec for method in CONTROL_METHODS), metaschema=True)
    assert [entry["name"] for entry in document["methods"]] == sorted(CONTROL_METHODS)
    assert all(entry["httpExposed"] is False for entry in document["methods"])
    maintenance_read_names = {spec.name for spec, _handler in MAINTENANCE_BINDINGS}
    assert set(CONTROL_METHODS).isdisjoint(maintenance_read_names)
    assert all(not spec.mutates and spec.http_exposed for spec, _ in MAINTENANCE_BINDINGS)
    assert len(CONTROL_BINDINGS) == len(CONTROL_METHODS)
    assert sum(spec.http_exposed for spec, _ in CONTROL_BINDINGS) == 0


def test_b6a_methods_are_registered_and_migrated_out_of_router_only() -> None:
    expected = set(CONTROL_METHODS)
    assert expected <= set(METHOD_REGISTRY.names)
    assert expected <= MIGRATED_METHODS
    assert expected.isdisjoint(ROUTER_ONLY_METHODS)
    legacy_baseline = json.loads(
        (ROOT / "scripts/ci/legacy-method-baseline.json").read_text(encoding="utf-8")
    )
    assert expected.isdisjoint(legacy_baseline["methods"])
    architecture_findings = json.loads(
        (ROOT / "scripts/ci/daemon-request-architecture-baseline.json").read_text(
            encoding="utf-8"
        )
    )["findings"]
    undeclared_subjects = {
        row["subject"]
        for row in architecture_findings
        if row["kind"] == "undeclared-method"
    }
    assert "autoupdate_run.operation:autoupdate.trigger" not in undeclared_subjects
    assert "agent_stop.operation:down" not in undeclared_subjects


def test_autoupdate_family_is_completely_declared() -> None:
    assert {"autoupdate.history", "autoupdate.status", "autoupdate.trigger"} <= set(
        METHOD_REGISTRY.names
    )
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(ProxyApp(), "autoupdate.bogus", {})
    assert caught.value.code == ipc_errors.METHOD_NOT_FOUND


@pytest.mark.parametrize("method", CONTROL_METHODS)
def test_declarations_keep_ipc_only_mutation_retry_and_handler_owned_params(
    method: str,
) -> None:
    spec = _binding(method).spec
    assert spec.mode == "unary"
    assert spec.http_exposed is False
    assert spec.http_binding is None
    assert spec.ipc_param_validation == "handler"
    assert spec.confirmation == "none"
    assert spec.mutates is True
    assert spec.retry == "never"
    assert spec.idempotency is not None
    assert spec.idempotency.mode == "never"
    assert "local-operator" in set(spec.audience)
    assert spec.result_schema


@pytest.mark.parametrize("method", CONTROL_METHODS)
def test_serving_registry_binds_the_control_callbacks(
    method: str,
) -> None:
    callbacks = {spec.name: handler for spec, handler in CONTROL_BINDINGS}
    assert _binding(method).handler is callbacks[method]
    assert METHOD_REGISTRY.invoke(ProxyApp(), method, params_for(method)) == result_for(
        method
    )


def test_autoupdate_trigger_params_stay_open_and_reach_handler() -> None:
    spec = _binding("autoupdate.trigger").spec
    assert spec.params_schema["type"] == "object"
    assert set(spec.params_schema.get("properties", {})) == set()
    assert not spec.params_schema.get("required")
    assert spec.params_schema.get("additionalProperties") is not False
    params = {"legacyExtension": {"nested": [None, True, 3, "value"]}}
    assert Draft202012Validator(spec.params_schema).is_valid(params)
    app = ProxyApp()
    assert METHOD_REGISTRY.invoke(
        app, "autoupdate.trigger", params
    ) == result_for("autoupdate.trigger")
    assert len(app.calls) == 1


def test_down_params_pin_known_fields_keep_handler_semantics_and_exclude_keep_intent() -> (
    None
):
    spec = _binding("down").spec
    assert spec.params_schema["type"] == "object"
    assert set(spec.params_schema["properties"]) == DOWN_PARAM_FIELDS
    assert not spec.params_schema.get("required")
    assert "keep_intent" not in spec.params_schema["properties"]
    assert "keepIntent" not in spec.params_schema["properties"]
    assert spec.params_schema.get("additionalProperties") is not False
    validator = Draft202012Validator(spec.params_schema)
    for params in (
        {"all": True},
        {"all": True, "agentsOnly": True},
        {"target": "foo"},
        {"target": "foo", "provider": "pi", "agentsOnly": True},
        {"target": "foo", "all": 1, "agentsOnly": "true", "provider": None},
        {"target": "foo", "keep_intent": True, "keepIntent": True, "extra": [None, 2]},
    ):
        assert validator.is_valid(params), params
        app = ProxyApp()
        assert METHOD_REGISTRY.invoke(app, "down", params) == result_for(
            "down"
        )
        assert app.calls == [("down", params)]
        assert app.down_keep_intents == [False]


@pytest.mark.parametrize("method", CONTROL_METHODS)
def test_user_agent_admin_gate_does_not_claim_b6a_methods(method: str) -> None:
    spec = _binding(method).spec
    assert user_agent_admin.refused_target_param(spec) is None


@pytest.mark.parametrize(
    "result",
    [
        {
            "ok": True,
            "triggered": True,
            "reason": ACCEPTED_REASON,
            "scheduler": scheduler_status(
                include_last_error=False,
                running=True,
                pending=True,
                autoUpgradeEnabled=True,
                nextRunAt="2026-12-12T15:17:00",
                lastRun={"ok": True, "upgraded": False},
            ),
        },
        {
            "ok": True,
            "triggered": False,
            "reason": REJECTED_REASON,
            "scheduler": scheduler_status(
                include_last_error=True,
                running=False,
                active=False,
                pending=True,
                autoUpgradeEnabled=None,
                lastError="policy failed",
                lastRun={"ok": False, "error": "corrupt last run"},
            ),
        },
        {
            "ok": True,
            "triggered": False,
            "reason": REJECTED_REASON,
            "scheduler": scheduler_status(
                include_last_error=True,
                running=True,
                active=True,
                pending=False,
                lastTriggeredAt="2026-12-12T03:17:00",
                lastTrigger="ipc",
                lastExitCode=0,
                autoUpgradeEnabled=False,
                lastSkipReason="autoUpgrade disabled",
                lastRun=None,
                lastError=None,
            ),
        },
    ],
    ids=["inprocess-accepted", "authority-pending-rejected", "authority-active-rejected"],
)
def test_autoupdate_trigger_result_variants_survive_registry_validation(
    result: dict[str, Any],
) -> None:
    app = ProxyApp(result=result)
    assert METHOD_REGISTRY.invoke(app, "autoupdate.trigger", {}) == result


@pytest.mark.parametrize(
    "result",
    [
        {"ok": True, "removed": []},
        {"ok": True, "removed": ["lark:main", "pi:foo", "claude:bar"]},
    ],
    ids=["empty-removed", "adapter-and-harnesses"],
)
def test_down_result_variants_survive_registry_validation(
    result: dict[str, Any],
) -> None:
    app = ProxyApp(result=result)
    assert METHOD_REGISTRY.invoke(app, "down", {"target": "foo"}) == result


@pytest.mark.parametrize(
    ("method", "bad_result"),
    [
        (
            "autoupdate.trigger",
            {**result_for("autoupdate.trigger"), "unexpected": "secret-marker-b6a"},
        ),
        (
            "autoupdate.trigger",
            {"ok": True, "triggered": True, "reason": "secret-marker-b6a"},
        ),
        (
            "autoupdate.trigger",
            {**result_for("autoupdate.trigger"), "triggered": "secret-marker-b6a"},
        ),
        (
            "autoupdate.trigger",
            {**result_for("autoupdate.trigger"), "ok": False, "extra": "secret-marker-b6a"},
        ),
        (
            "autoupdate.trigger",
            {
                **result_for("autoupdate.trigger"),
                "scheduler": {"unexpected": "secret-marker-b6a"},
            },
        ),
        ("down", {"ok": True, "removed": [], "unexpected": "secret-marker-b6a"}),
        ("down", {"ok": True}),
        ("down", {"ok": False, "removed": ["secret-marker-b6a"]}),
        ("down", {"ok": True, "removed": [123]}),
    ],
)
def test_wrong_results_are_rejected_without_marker_leak(
    method: str, bad_result: dict[str, Any]
) -> None:
    app = ProxyApp(result=bad_result, status_override={"unexpected": "secret-marker-b6a"})
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params_for(method))
    assert caught.value.code == ipc_errors.DAEMON_ERROR
    assert "secret-marker-b6a" not in str(caught.value)


def test_observed_error_vocabularies_are_declared() -> None:
    trigger_errors = {
        error.code: error for error in _binding("autoupdate.trigger").spec.errors
    }
    assert set(trigger_errors) == AUTOUPDATE_TRIGGER_ERRORS
    assert ipc_errors.DAEMON_NOT_READY not in trigger_errors
    for code, error in trigger_errors.items():
        assert error.data_schema is None, code

    down_errors = {error.code: error for error in _binding("down").spec.errors}
    assert DOWN_STOP_ERRORS <= set(down_errors)
    assert ipc_errors.DAEMON_RESTORING in down_errors
    assert ipc_errors.DAEMON_ERROR in down_errors
    assert ipc_errors.CALLER_NOT_AUTHORIZED not in down_errors
    assert ipc_errors.TARGET_NOT_AUTHORIZED not in down_errors
    assert ipc_errors.USER_AGENT_IMMUTABLE not in down_errors
    unknown_error = down_errors[ipc_errors.SUBMIT_OUTCOME_UNKNOWN]
    assert unknown_error.data_schema is not None
    assert set(unknown_error.data_schema["required"]) == {"operationId"}
    for code in set(down_errors) - {ipc_errors.SUBMIT_OUTCOME_UNKNOWN}:
        assert down_errors[code].data_schema is None, code


@pytest.mark.parametrize(
    ("method", "code", "data"),
    [
        ("autoupdate.trigger", "UNDECLARED_AUTOUPDATE_CODE", None),
        ("autoupdate.trigger", ipc_errors.DAEMON_NOT_READY, None),
        (
            "autoupdate.trigger",
            ipc_errors.DAEMON_ERROR,
            {"detail": "secret-marker-b6a"},
        ),
        ("down", "UNDECLARED_DOWN_CODE", None),
        ("down", ipc_errors.INVALID_ARGUMENT, {"target": "secret-marker-b6a"}),
        (
            "down",
            ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
            {"operationId": "secret-marker-b6a", "extra": True},
        ),
        ("down", ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {}),
    ],
)
def test_undeclared_error_and_malformed_error_data_fold_without_marker_leak(
    method: str, code: str, data: dict[str, Any] | None
) -> None:
    app = ProxyApp(error=DaemonRequestError(code, "secret-marker-b6a refusal", data))
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params_for(method))
    assert caught.value.code == ipc_errors.DAEMON_ERROR
    assert "secret-marker-b6a" not in str(caught.value)


def test_legacy_router_branches_retire_while_stats_and_relay_remain() -> None:
    source = inspect.getsource(ipc_router._IpcDispatchMixin.handle)
    for method in CONTROL_METHODS:
        assert f'if method == "{method}":' not in source
        assert method in ipc_router._IPC_STATS_METHODS
    assert 'if method == "worker.channel.request":' in source
    assert ipc_router._NAMES_CHECKED_BEFORE_REFUSAL == ()
