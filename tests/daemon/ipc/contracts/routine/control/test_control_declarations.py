"""B4 declaration, ownership-order, result and router-retirement pins."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from mobe.core.app.application.ports import RoutinePortError
from mobe.core.edge.api.ipc import router as ipc_router
from mobe.core.edge.api.request_catalog import (
    METHOD_REGISTRY,
    MIGRATED_FAMILIES,
    MIGRATED_METHODS,
)
from mobe.core.edge.api.request_catalog.migration import ROUTER_ONLY_METHODS
from mobe.kernel import DaemonRequestError, ipc_errors

from .support import CONTROL_METHODS, PARAM_FIELDS, ProxyApp, params_for, result_for

ROOT = Path(__file__).resolve().parents[6]


def _binding(method: str):
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None, method
    return binding


def test_exact_b4_registry_router_family_and_ledger_accounting() -> None:
    expected = set(CONTROL_METHODS)
    assert len(METHOD_REGISTRY.names) == 248
    assert sum(spec.http_exposed for spec in METHOD_REGISTRY.specs) == 148
    assert expected <= set(METHOD_REGISTRY.names)
    assert expected <= MIGRATED_METHODS
    assert expected.isdisjoint(ROUTER_ONLY_METHODS)
    assert len(ROUTER_ONLY_METHODS) == 4
    assert MIGRATED_FAMILIES == {
        "daemon",
        "dispatch",
        "identity",
        "orgfs",
        "pac",
        "routine",
        "user",
        "userKey",
        "workflow",
    }
    baseline = json.loads(
        (ROOT / "scripts/ci/legacy-method-baseline.json").read_text(encoding="utf-8")
    )
    assert len(baseline["methods"]) == 6
    assert baseline["prefixes"] == []
    assert expected.isdisjoint(baseline["methods"])


def test_cli_architecture_baseline_loses_exactly_the_migrated_method_rows() -> None:
    findings = json.loads(
        (ROOT / "scripts/ci/daemon-request-architecture-baseline.json").read_text(
            encoding="utf-8"
        )
    )["findings"]
    undeclared = [row for row in findings if row["kind"] == "undeclared-method"]
    assert len(undeclared) == 11
    assert not any(
        any(method in row["subject"] for method in CONTROL_METHODS)
        for row in undeclared
    )


def test_routine_family_is_completely_declared_after_b4() -> None:
    assert {name for name in METHOD_REGISTRY.names if name.startswith("routine.")} == {
        "routine.add",
        "routine.audit",
        "routine.list",
        "routine.pause",
        "routine.plan",
        "routine.remove",
        "routine.resume",
        "routine.set",
        "routine.status",
    }


@pytest.mark.parametrize("method", CONTROL_METHODS)
def test_declarations_keep_ipc_mutation_retry_and_audience_semantics(
    method: str,
) -> None:
    spec = _binding(method).spec
    assert spec.owner == "daemon.routine"
    assert spec.mode == "unary"
    assert spec.http_exposed is False
    assert spec.http_binding is None
    assert spec.ipc_param_validation == "handler"
    assert spec.confirmation == "none"
    assert spec.mutates is True
    assert spec.retry == "never"
    assert spec.idempotency is not None
    assert spec.idempotency.mode == "never"
    assert set(spec.audience) == {"local-operator", "bound-agent"}
    assert spec.result_schema


@pytest.mark.parametrize("method", CONTROL_METHODS)
def test_open_legacy_params_are_copied_and_directly_delegated(method: str) -> None:
    spec = _binding(method).spec
    assert spec.params_schema["type"] == "object"
    assert set(spec.params_schema["properties"]) == PARAM_FIELDS[method]
    assert spec.params_schema.get("additionalProperties") is not False
    params = params_for(method)
    params["legacyExtension"] = {"any": [None, True, 3, "value"]}
    assert Draft202012Validator(spec.params_schema).is_valid(params)
    app = ProxyApp()

    assert METHOD_REGISTRY.invoke(
        app, method, params, trusted_message_origin="worker"
    ) == result_for(method)

    assert app.calls == [(method, params)]
    assert app.calls[0][1] is not params
    assert app.events[0][0] == "caller"


@pytest.mark.parametrize("method", CONTROL_METHODS)
def test_caller_admission_precedes_the_business_handler(method: str) -> None:
    app = ProxyApp()

    METHOD_REGISTRY.invoke(app, method, params_for(method))

    assert [event[0] for event in app.events] == ["caller", method]
    assert app.current == {"owner": "user:owner", "actor": "agent:owner:node:duty"}


@pytest.mark.parametrize("method", ["routine.remove", "routine.set"])
def test_nonowner_is_checked_against_routine_owner_and_actor(method: str) -> None:
    app = ProxyApp(caller="agent:owner:node:foreign", allowed=True)

    assert METHOD_REGISTRY.invoke(app, method, params_for(method)) == result_for(method)

    assert [event[0] for event in app.events] == [
        "caller",
        "status",
        "caller_is",
        method,
    ]
    assert app.events[2] == (
        "caller_is",
        "agent:owner:node:foreign",
        "user:owner",
        "agent:owner:node:duty",
    )


@pytest.mark.parametrize("method", ["routine.remove", "routine.set"])
def test_foreign_nonowner_refusal_is_exact_and_prevents_side_effects(
    method: str,
) -> None:
    app = ProxyApp(caller="agent:owner:node:foreign", allowed=False)

    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params_for(method))

    assert caught.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    assert str(caught.value) == "caller does not own this routine"
    assert caught.value.data is None
    assert app.calls == []


@pytest.mark.parametrize("method", ["routine.remove", "routine.set"])
def test_owner_bypass_skips_status_and_identity_matching(method: str) -> None:
    app = ProxyApp(caller="user:owner", allowed=False)

    METHOD_REGISTRY.invoke(app, method, params_for(method))

    assert [event[0] for event in app.events] == ["caller", method]


@pytest.mark.parametrize("method", ["routine.remove", "routine.set"])
@pytest.mark.parametrize("name", [None, "", 3])
def test_nonowner_name_validation_precedes_status_and_mutation(
    method: str, name: Any
) -> None:
    params = params_for(method)
    params["name"] = name
    app = ProxyApp(caller="agent:owner:node:foreign")

    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params)

    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert [event[0] for event in app.events] == ["caller"]


@pytest.mark.parametrize("method", CONTROL_METHODS)
def test_unavailable_service_still_preserves_caller_then_helper_order(
    method: str,
) -> None:
    app = ProxyApp(service_present=False)

    METHOD_REGISTRY.invoke(app, method, params_for(method))

    assert [event[0] for event in app.events] == ["caller", method]


@pytest.mark.parametrize("method", ["routine.remove", "routine.set"])
def test_nonowner_status_port_error_is_not_translated_or_folded(method: str) -> None:
    error = RoutinePortError("ROUTINE_NOT_FOUND", "missing", {"source": "status"})
    app = ProxyApp(caller="agent:owner:node:foreign", status_error=error)

    with pytest.raises(RoutinePortError) as caught:
        METHOD_REGISTRY.invoke(app, method, params_for(method))

    assert caught.value is error
    assert app.calls == []


@pytest.mark.parametrize(
    "result",
    [
        {"name": "duty", "removed": True},
        {"removed": False},
        {
            "name": "duty",
            "removed": True,
            "coordinator": {
                "actor": "agent:owner:node:a.abcdefghijklmnopqrstuvwxyz",
                "retired": True,
                "changed": False,
                "producerExtension": {"future": [None, True, 3]},
            },
        },
    ],
    ids=["legacy", "coordinator-already-absent", "coordinator-retired"],
)
def test_every_real_remove_result_variant_survives(result: dict[str, Any]) -> None:
    app = ProxyApp(result=result)
    assert (
        METHOD_REGISTRY.invoke(app, "routine.remove", params_for("routine.remove"))
        == result
    )


def test_add_coordinator_detail_remains_producer_owned() -> None:
    result = {
        **result_for("routine.add"),
        "coordinator": {
            "actor": "agent:owner:node:coordinator",
            "restored": False,
            "changed": True,
            "producerExtension": {"future": [None, True, 3]},
        },
    }
    app = ProxyApp(result=result)
    assert (
        METHOD_REGISTRY.invoke(app, "routine.add", params_for("routine.add")) == result
    )


@pytest.mark.parametrize("enabled", [True, False])
def test_set_enabled_projection_variants_survive(enabled: bool) -> None:
    result = {"name": "duty", "enabled": enabled}
    app = ProxyApp(result=result)
    assert (
        METHOD_REGISTRY.invoke(app, "routine.set", params_for("routine.set")) == result
    )


@pytest.mark.parametrize("method", CONTROL_METHODS)
def test_undeclared_result_is_refused_without_marker_leak(method: str) -> None:
    marker = "injected-routine-result-marker"
    app = ProxyApp(result={**result_for(method), "unexpected": marker})
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params_for(method))
    assert caught.value.code == ipc_errors.DAEMON_ERROR
    assert marker not in str(caught.value)


def test_three_legacy_branches_and_prefix_precheck_retire_but_survivors_remain() -> (
    None
):
    source = inspect.getsource(ipc_router._IpcDispatchMixin.handle)
    for method in CONTROL_METHODS:
        assert f'if method == "{method}":' not in source
        assert method in ipc_router._IPC_STATS_METHODS
    assert 'method.startswith("routine.")' not in source
    assert ipc_router._NAMES_CHECKED_BEFORE_REFUSAL == ()
    assert 'if method == "down":' in source
    assert 'if method == "worker.channel.request":' in source
    assert 'if method == "autoupdate.trigger":' in source


def test_unknown_routine_name_remains_method_not_found() -> None:
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(ProxyApp(), "routine.bogus", {})
    assert caught.value.code == ipc_errors.METHOD_NOT_FOUND
