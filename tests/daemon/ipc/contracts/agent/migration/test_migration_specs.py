"""B2 declarations, producer-shaped results, and legacy dispatch retirement."""

from __future__ import annotations

import inspect
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from mobe.core.app.application.actors.agents_admin import migration as agents_migration
from mobe.core.app.application.actors.agents_admin import registry_ops
from mobe.core.domain.cells.kinds.agent.migration._base import MigrationPhase
from mobe.core.edge.api.ipc import router as ipc_router
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY, MIGRATED_FAMILIES
from mobe.core.edge.api.request_catalog.migration import (
    MIGRATED_METHODS,
    ROUTER_ONLY_METHODS,
)
from mobe.kernel import DaemonRequestError, ipc_errors

from .support import (
    HOME_MIGRATION_METHODS,
    LegacyApp,
    MIGRATION_METHODS,
    MIGRATION_PHASES,
    dry_run_rebind_result,
    migration_result,
    params_for,
    preflight_result,
    success_result,
)

PARAMETERS = {
    "agent.config.rebind": (
        {"name", "source", "rollbackReceiptId", "dryRun"},
        {"name"},
    ),
    "agent.migrate.preflight": ({"agent", "manifest"}, {"agent", "manifest"}),
    "agent.migrate.execute": (
        {"agent", "migrationId"},
        {"agent", "migrationId"},
    ),
    "agent.migrate.rollback": (
        {"agent", "migrationId", "authorizationWindow"},
        {"agent", "migrationId", "authorizationWindow"},
    ),
}
MIGRATION_RECORD_FIELDS = {
    "schemaVersion",
    "migrationId",
    "planDigest",
    "actor",
    "phase",
    "startedAtMs",
    "updatedAtMs",
    "deadlineMs",
    "nextResponsible",
    "failurePhase",
    "failureCategory",
}
REBIND_RESULT_FIELDS = {
    "ok",
    "name",
    "dryRun",
    "state",
    "receiptId",
    "beforeHash",
    "afterHash",
    "beforeConfigDigest",
    "afterConfigDigest",
    "source",
    "target",
    "projectionChanges",
    "receipt",
    "validation",
}


def _binding(name: str):
    binding = METHOD_REGISTRY.get(name)
    assert binding is not None, name
    return binding


def _valid_result(method: str, root: Any = None) -> dict[str, Any]:
    if method == "agent.config.rebind":
        assert root is not None
        return dry_run_rebind_result(root)
    return success_result(method)


def test_all_four_are_registered_and_migrated_out_of_router_only() -> None:
    expected = set(MIGRATION_METHODS)
    assert expected <= set(METHOD_REGISTRY.names)
    assert expected <= MIGRATED_METHODS
    assert expected.isdisjoint(ROUTER_ONLY_METHODS)
    assert "agent" not in MIGRATED_FAMILIES
    assert len(set(MIGRATION_METHODS)) == 4


@pytest.mark.parametrize("name", MIGRATION_METHODS)
def test_every_declaration_is_an_ipc_only_never_retried_mutation(name: str) -> None:
    spec = _binding(name).spec
    assert spec.mode == "unary"
    assert spec.http_exposed is False
    assert spec.http_binding is None
    assert spec.ipc_param_validation == "handler"
    assert spec.confirmation == "none"
    assert spec.mutates is True
    assert spec.retry == "never"
    assert spec.idempotency is not None
    assert spec.idempotency.mode == "never"
    assert spec.result_schema


@pytest.mark.parametrize("name", MIGRATION_METHODS)
def test_params_match_legacy_without_closing_extensions(name: str) -> None:
    spec = _binding(name).spec
    properties, required = PARAMETERS[name]
    assert spec.params_schema["type"] == "object"
    assert set(spec.params_schema["properties"]) == properties
    assert set(spec.params_schema.get("required", ())) == required
    assert spec.params_schema.get("additionalProperties") is not False
    params = params_for(name)
    params["legacyExtension"] = {"any": [None, True, 3, "value"]}
    assert Draft202012Validator(spec.params_schema).is_valid(params)


def test_rebind_schema_leaves_source_exclusion_and_dry_run_rules_to_handler() -> None:
    spec = _binding("agent.config.rebind").spec
    validator = Draft202012Validator(spec.params_schema)
    assert validator.is_valid({"name": "worker", "source": "source"})
    assert validator.is_valid({"name": "worker", "rollbackReceiptId": "a" * 32})
    assert validator.is_valid(
        {
            "name": "worker",
            "source": "source",
            "rollbackReceiptId": "a" * 32,
            "dryRun": True,
        }
    )


def test_preflight_result_is_the_persisted_producer_shape() -> None:
    expected = preflight_result()
    params = params_for("agent.migrate.preflight")
    app = LegacyApp(result=expected)
    actual = METHOD_REGISTRY.invoke(app, "agent.migrate.preflight", params)
    assert actual == expected
    assert set(actual) == {
        "ok",
        "agent",
        "migrationId",
        "planDigest",
        "createdAtMs",
        "persisted",
    }
    assert actual["ok"] is True
    assert actual["persisted"] is True
    assert app.calls == [("agent.migrate.preflight", params)]


@pytest.mark.parametrize("method", HOME_MIGRATION_METHODS[1:])
@pytest.mark.parametrize("phase", MIGRATION_PHASES)
def test_every_migration_record_phase_survives_result_validation(
    method: str, phase: str
) -> None:
    expected = migration_result(phase)
    params = params_for(method)
    app = LegacyApp(result=expected)
    actual = METHOD_REGISTRY.invoke(app, method, params)
    assert actual == expected
    assert set(actual) == {"ok", "migration"}
    assert set(actual["migration"]) == MIGRATION_RECORD_FIELDS
    assert actual["migration"]["phase"] == MigrationPhase(phase).value
    assert app.calls == [(method, params)]


def test_real_dry_run_rebind_result_survives_with_open_nested_receipt(
    tmp_path: Any,
) -> None:
    expected = dry_run_rebind_result(tmp_path)
    params = params_for("agent.config.rebind")
    params["source"] = expected["source"]
    app = LegacyApp(result=expected)
    actual = METHOD_REGISTRY.invoke(app, "agent.config.rebind", params)
    assert actual == expected
    assert set(actual) == REBIND_RESULT_FIELDS
    assert actual["ok"] is True
    assert actual["dryRun"] is True
    assert actual["receiptId"] is None
    assert actual["receipt"]["receiptId"] is None
    assert actual["state"] == "validated"
    assert actual["validation"]["harnesses"] == ["pi"]
    assert app.calls == [("agent.config.rebind", params)]


@pytest.mark.parametrize("method", MIGRATION_METHODS)
def test_an_out_of_contract_result_is_refused(method: str) -> None:
    params = params_for(method)
    app = LegacyApp(result={"ok": True, "unexpected": "not-declared"})
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params)
    assert caught.value.code == ipc_errors.DAEMON_ERROR
    assert "not-declared" not in str(caught.value)
    assert app.calls == [(method, params)]


@pytest.mark.parametrize("method", MIGRATION_METHODS)
def test_unknown_legacy_params_reach_the_authoritative_handler(
    method: str, tmp_path: Any
) -> None:
    params = params_for(method)
    params["legacyExtension"] = {"kept": [1, None, False]}
    result = _valid_result(method, tmp_path)
    if method == "agent.config.rebind":
        params["source"] = result["source"]
    app = LegacyApp(result=result)
    assert METHOD_REGISTRY.invoke(app, method, params) == result
    assert app.calls == [(method, params)]


def test_open_agent_and_migration_prefix_dispatch_are_retired() -> None:
    router_source = inspect.getsource(ipc_router._IpcDispatchMixin.handle)
    registry_source = inspect.getsource(registry_ops._AgentRegistryOpsMixin._handle_agent)
    migration_source = inspect.getsource(
        agents_migration._AgentMigrationMixin._handle_agent_migration
    )
    assert 'method.startswith("agent.")' not in router_source
    assert 'method.startswith("agent.migrate.")' not in registry_source
    assert 'method.startswith("agent.migrate.")' not in migration_source
    assert ipc_router._NAMES_CHECKED_BEFORE_REFUSAL == ("routine.",)
    for name in MIGRATION_METHODS:
        assert name in METHOD_REGISTRY


def test_surviving_legacy_router_branches_are_not_removed_with_agent() -> None:
    source = inspect.getsource(ipc_router._IpcDispatchMixin.handle)
    for line in (
        'if method == "worker.channel.request":',
        'if method == "autoupdate.trigger":',
        'if method == "ps":',
        'if method == "outbox.prune":',
        'if method == "down":',
        'if method == "shutdown":',
    ):
        assert line in source
