"""B1 registry declarations and legal legacy result shapes."""

from __future__ import annotations

from typing import Any

import pytest
from jsonschema import Draft202012Validator

from mobe.core.domain.cells.user_agent import USER_AGENT_NAME
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY, MIGRATED_FAMILIES
from mobe.core.edge.api.request_catalog.migration import (
    MIGRATED_METHODS,
    ROUTER_ONLY_METHODS,
)

from .support import (
    ADMIN_METHODS,
    BLOCKED,
    PASS,
    UNKNOWN,
    LegacyApp,
    params_for,
    readiness_result,
    success_result,
)

READ_METHODS = frozenset({"agent.get", "agent.readiness", "agent.grants"})
PARAMETERS = {
    "agent.get": ({"name"}, {"name"}),
    "agent.readiness": (
        {
            "name", "role", "harness", "tools", "workPaths", "forgejoIdentity",
            "timeoutSeconds", "cwd", "expectLogin", "forgejoHost",
        },
        {"name", "role"},
    ),
    "agent.grant": (
        {"actor", "grantId", "capability", "scope", "revision"},
        {"actor", "grantId", "capability", "scope", "revision"},
    ),
    "agent.grants": ({"actor", "audit"}, set()),
    "agent.revoke": ({"actor", "grantId"}, {"actor", "grantId"}),
    "agent.unblock": ({"name"}, {"name"}),
    "agent.restore-policy": ({"name", "policy", "list"}, set()),
    "agent.restore-threshold": ({"thresholdMs"}, {"thresholdMs"}),
}


def _binding(name: str):
    binding = METHOD_REGISTRY.get(name)
    assert binding is not None, name
    return binding


def test_all_eight_are_registered_and_migrated_out_of_router_only() -> None:
    expected = set(ADMIN_METHODS)
    assert expected <= set(METHOD_REGISTRY.names)
    assert expected <= MIGRATED_METHODS
    assert expected.isdisjoint(ROUTER_ONLY_METHODS)
    assert "agent" not in MIGRATED_FAMILIES
    assert METHOD_REGISTRY.names.count("agent.restore-policy") == 1
    assert "agent.restore-policy.list" not in METHOD_REGISTRY


@pytest.mark.parametrize("name", ADMIN_METHODS)
def test_every_declaration_is_ipc_only_with_handler_owned_params(name: str) -> None:
    spec = _binding(name).spec
    assert spec.mode == "unary"
    assert spec.http_exposed is False
    assert spec.http_binding is None
    assert spec.ipc_param_validation == "handler"
    assert spec.confirmation == "none"
    assert spec.mutates is (name not in READ_METHODS)
    assert spec.retry == ("safe" if name in READ_METHODS else "never")
    assert spec.idempotency is not None
    assert spec.idempotency.mode == spec.retry
    assert spec.result_schema


@pytest.mark.parametrize("name", ADMIN_METHODS)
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


def test_restore_policy_is_one_read_write_method() -> None:
    spec = _binding("agent.restore-policy").spec
    validator = Draft202012Validator(spec.params_schema)
    assert validator.is_valid({"list": True})
    assert validator.is_valid({"name": "worker", "policy": "never"})
    assert validator.is_valid({"list": True, "name": USER_AGENT_NAME})


def _case(method: str, **changes: Any) -> tuple[str, dict[str, Any], dict[str, Any]]:
    params = params_for(method)
    params.update(changes)
    return method, params, success_result(method, params)


def _cases() -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    cases = [
        _case("agent.get"),
        _case("agent.get", name=USER_AGENT_NAME),
        _case("agent.grant"),
        _case("agent.grants"),
        _case("agent.grants", audit=True),
        _case("agent.revoke"),
        _case("agent.unblock"),
        _case("agent.restore-policy", list=True),
        _case("agent.restore-policy", list=True, degraded=True),
        _case("agent.restore-policy", policy="active"),
        _case("agent.restore-policy", policy="always"),
        _case("agent.restore-policy", policy="never"),
        _case("agent.restore-threshold", thresholdMs=0),
        _case("agent.restore-threshold", thresholdMs=43_200_000),
    ]
    for status in (PASS, BLOCKED, UNKNOWN):
        cases.append(
            ("agent.readiness", params_for("agent.readiness"), readiness_result(status))
        )
    revoked = _case("agent.revoke")
    revoked[2]["revoked"] = False
    cases.append(revoked)
    unblocked = _case("agent.unblock")
    unblocked[2]["changed"] = True
    cases.append(unblocked)
    return cases


@pytest.mark.parametrize(("method", "params", "expected"), _cases())
def test_legal_legacy_results_pass_through_unchanged(
    method: str, params: dict[str, Any], expected: dict[str, Any]
) -> None:
    app = LegacyApp(result=expected)
    actual = METHOD_REGISTRY.invoke(app, method, params)
    assert actual == expected
    assert app.calls == [(method, params)]


def test_unblock_result_does_not_gain_an_ok_field() -> None:
    params = params_for("agent.unblock")
    app = LegacyApp()
    result = METHOD_REGISTRY.invoke(app, "agent.unblock", params)
    assert result == {"actor": "worker", "changed": False}
    assert "ok" not in result


def test_grants_audit_and_inventory_results_are_distinct_shapes() -> None:
    inventory_params = params_for("agent.grants")
    inventory_app = LegacyApp()
    inventory = METHOD_REGISTRY.invoke(inventory_app, "agent.grants", inventory_params)
    assert set(inventory) == {"ok", "grants"}
    audit_params = {**inventory_params, "audit": True}
    audit_app = LegacyApp()
    audit = METHOD_REGISTRY.invoke(audit_app, "agent.grants", audit_params)
    assert set(audit) == {"ok", "journal"}
    assert set(audit["journal"][0]) == {
        "seq", "atMs", "actor", "entityToken", "action", "grantId",
        "capability", "scope", "by", "revision", "note",
    }
