"""Contract, validation, and error-mapping tests for ``user.provider.setEnabled``."""

from types import SimpleNamespace

import pytest
from jsonschema import FormatChecker

from mobe.core.edge.api.request_catalog.migration import MIGRATED_METHODS
from mobe.core.edge.api.request_catalog.provider_accounts.examples import (
    EXAMPLES as ACCOUNT_EXAMPLES,
)
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.core.runtime.ports import ModelProviderError
from mobe.kernel import (
    DaemonRequestError,
    HttpBinding,
    IdentityBinding,
    SchemaValidator,
    ipc_errors,
    project_http_params_schema,
    validate_method_example_sets,
)

METHOD = "user.provider.setEnabled"
EXISTING = (
    "user.provider.list",
    "user.provider.catalog",
    "user.provider.login",
    "user.provider.logout",
    "user.provider.login.status",
    "user.provider.login.cancel",
    "user.provider.login.callback",
)


def _http_validator():
    spec = METHOD_REGISTRY.get(METHOD).spec
    projected = project_http_params_schema(spec.params_schema, spec.http_binding.params_constraints)
    return SchemaValidator(projected, format_checker=FormatChecker())


def test_directory_update_has_closed_confirmed_write_shapes():
    method = "user.provider.update"
    spec = METHOD_REGISTRY.get(method).spec
    assert spec.http_exposed and spec.mutates and spec.retry == "never"
    validator = SchemaValidator(spec.params_schema, format_checker=FormatChecker())
    target = {"provider": "example", "expectedRevision": "a" * 64}
    settings = {"mode": "selected", "models": ["demo"], "unlisted": False, "fallback": []}
    create = {"provider": "sample", "action": "create", "custom": {
        "label": "Sample", "baseUrl": "synthetic", "protocol": "chat", "models": ["demo"],
    }}
    assert validator.is_valid(create)
    assert not validator.is_valid({**create, "confirm": True})
    assert not validator.is_valid({**create, "expectedRevision": "a" * 64})
    assert spec.params_schema["properties"]["secret"]["writeOnly"]
    assert validator.is_valid({**target, "action": "save", "settings": settings})
    preference = {"id": "demo", "name": "Short", "images": True, "output": 256, "efforts": ["medium"]}
    for change, valid in [(preference, True), ({**preference, "output": 0}, False), ({"id": "demo", "headers": {}}, False)]:
        assert validator.is_valid({**target, "action": "save", "settings": {**settings, "preferences": [change]}}) is valid
    assert validator.is_valid({**target, "action": "remove", "confirm": True})
    for extra in [
        {"action": "remove"}, {"action": "remove", "confirm": False},
        {"action": "remove", "confirm": True, "settings": settings},
        {"action": "save"}, {"action": "save", "settings": {**settings, "secret": "private"}},
        {"action": "save", "settings": settings, "secret": "private"},
        {"action": "remove", "confirm": True, "secret": "private"},
    ]:
        assert not validator.is_valid({**target, **extra})
    calls = []
    app = SimpleNamespace(provider_accounts=SimpleNamespace(update_entry=lambda **kw: calls.append(kw)))
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(app, method, create, trusted_message_origin="agent")
    assert refused.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    assert not calls


def test_set_enabled_spec_migration_examples_and_preserved_schemas():
    assert METHOD in METHOD_REGISTRY and METHOD in MIGRATED_METHODS
    METHOD_REGISTRY.verify()
    spec = METHOD_REGISTRY.get(METHOD).spec
    assert (spec.mode, spec.mutates, spec.retry) == ("unary", True, "never")
    assert spec.audience == ("local-operator",) and spec.http_exposed is True
    assert spec.http_binding == HttpBinding(IdentityBinding("none"))
    assert spec.params_schema["additionalProperties"] is False
    assert set(spec.params_schema["properties"]) == {"provider", "scope", "enabled", "keyId", "impactVersion"}
    assert list(spec.params_schema["properties"]["scope"]["enum"]) == ["provider", "key"]
    assert set(spec.params_schema["required"]) == {"provider", "scope", "enabled"}
    assert set(spec.result_schema["properties"]) == {
        "provider", "scope", "enabled", "keyId", "unavailable", "impactAfter",
    }
    for name in (METHOD, "user.provider.logout"):
        binding = METHOD_REGISTRY.get(name).spec
        assert ipc_errors.PREVIEW_STALE in {err.code for err in binding.errors}
        assert "impactVersion" in binding.params_schema["properties"]
        assert "impactVersion" not in binding.result_schema["properties"]
    assert ipc_errors.UNSUPPORTED_CAPABILITY in {err.code for err in spec.errors}
    for name in EXISTING:
        existing_spec = METHOD_REGISTRY.get(name).spec
        assert ipc_errors.UNSUPPORTED_CAPABILITY not in {err.code for err in existing_spec.errors}
    assert METHOD_REGISTRY.get("user.provider.login").spec.params_schema["properties"]["secret"]["writeOnly"] is True
    assert METHOD_REGISTRY.get("user.provider.login.callback").spec.params_schema["properties"]["callbackUrl"]["writeOnly"] is True
    assert set(METHOD_REGISTRY.get("user.provider.catalog").spec.params_schema["properties"]) == {
        "includeDirectory", "connectOnly",
    }
    by_method = {
        item.method: item
        for item in validate_method_example_sets(METHOD_REGISTRY.specs, ACCOUNT_EXAMPLES)
    }
    cases = by_method[METHOD].cases
    assert {"success", "invalid-params", "domain-error"} <= {c.kind for c in cases}
    assert {ipc_errors.MODEL_CONFIGURATION_CONFLICT, ipc_errors.UNSUPPORTED_CAPABILITY} <= {
        c.error.code for c in cases if c.error is not None
    }
    catalog_ok = next(c for c in by_method["user.provider.catalog"].cases if c.name == "accepted")
    caps = {row["provider"]: row for row in catalog_ok.result["capabilities"]}
    assert caps["example"]["canSetEnabled"] is True
    assert caps["example"]["keys"][0]["canSetEnabled"] is True
    assert caps["example-managed"]["canSetEnabled"] is False
    assert caps["example-managed"]["keys"][0]["canSetEnabled"] is False


@pytest.mark.parametrize(
    "params",
    [
        {"provider": "demo", "scope": "provider", "enabled": False},
        {"provider": "demo", "scope": "provider", "enabled": True},
        {"provider": "demo", "scope": "key", "keyId": "k1", "enabled": False},
        {"provider": "demo", "scope": "key", "keyId": "k1", "enabled": True},
    ],
)
def test_set_enabled_valid_targets_pass_ipc_and_http(params):
    assert _http_validator().is_valid(params)
    calls = []
    app = SimpleNamespace(provider_accounts=SimpleNamespace(set_enabled=lambda **kw: calls.append(kw) or dict(kw)))
    assert METHOD_REGISTRY.invoke(app, METHOD, params, trusted_message_origin="ipc") == params
    assert calls == [params]


@pytest.mark.parametrize(
    "params",
    [
        {"provider": "demo", "scope": "provider", "keyId": "k1", "enabled": False},
        {"provider": "demo", "scope": "key", "enabled": False},
        {"provider": "demo", "scope": "key", "keyId": "", "enabled": False},
        {"provider": "demo", "scope": "account", "enabled": False},
        {"provider": "demo", "scope": "account", "accountId": "a1", "enabled": False},
        {"provider": "demo", "scope": "provider", "accountId": "a1", "enabled": False},
        {"provider": "demo", "scope": "key", "keyId": "k1", "enabled": 1},
        {"provider": "demo", "scope": "provider", "enabled": False, "hours": 0},
        {"provider": "../bad", "scope": "provider", "enabled": False},
        {"provider": "demo", "scope": "provider"},
    ],
)
def test_set_enabled_invalid_targets_rejected_on_ipc_and_http(params):
    assert not _http_validator().is_valid(params)
    calls = []
    app = SimpleNamespace(provider_accounts=SimpleNamespace(set_enabled=lambda **kw: calls.append(kw) or kw))
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, METHOD, params, trusted_message_origin="ipc")
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT and calls == []


@pytest.mark.parametrize("origin", [None, "worker", "http"])
def test_set_enabled_refuses_unauthorized_origin_and_malformed_result(origin):
    calls = []
    bad_row = {"provider": "demo", "scope": "provider", "keyId": "bad", "enabled": False}
    app = SimpleNamespace(provider_accounts=SimpleNamespace(set_enabled=lambda **kw: calls.append(kw) or bad_row))
    valid = {"provider": "demo", "scope": "provider", "enabled": False}
    with pytest.raises(DaemonRequestError) as denied:
        METHOD_REGISTRY.invoke(app, METHOD, valid, trusted_message_origin=origin)
    assert denied.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED and calls == []
    with pytest.raises(DaemonRequestError) as identity:
        METHOD_REGISTRY.invoke(app, METHOD, {**valid, "actor": "a"}, trusted_message_origin="ipc")
    assert identity.value.code == ipc_errors.INVALID_ARGUMENT and calls == []
    with pytest.raises(DaemonRequestError) as bad:
        METHOD_REGISTRY.invoke(app, METHOD, valid, trusted_message_origin="ipc")
    assert bad.value.code == ipc_errors.DAEMON_ERROR


@pytest.mark.parametrize(
    ("method", "params", "port_attr", "reason", "expected_code", "expected_text"),
    [
        (METHOD, {"provider": "demo", "scope": "provider", "enabled": False}, "set_enabled", "change_unsupported", ipc_errors.UNSUPPORTED_CAPABILITY, "Update Magpie"),
        ("user.provider.update", {"provider": "demo", "action": "remove", "expectedRevision": "a" * 64, "confirm": True}, "update_entry", "change_unsupported", ipc_errors.UNSUPPORTED_CAPABILITY, "Update Magpie"),
        ("user.provider.update", {"provider": "demo", "action": "remove", "expectedRevision": "a" * 64, "confirm": True}, "update_entry", "outcome_unknown", ipc_errors.SUBMIT_OUTCOME_UNKNOWN, "Check it in Magpie"),
        (METHOD, {"provider": "demo", "scope": "provider", "enabled": False}, "set_enabled", "managed_provider", ipc_errors.MODEL_CONFIGURATION_CONFLICT, "service grant"),
        (METHOD, {"provider": "demo", "scope": "key", "keyId": "k1", "enabled": False}, "set_enabled", "last_key_in_use", ipc_errors.MODEL_CONFIGURATION_CONFLICT, "disabling"),
        (METHOD, {"provider": "demo", "scope": "key", "keyId": "k1", "enabled": False}, "set_enabled", "target_not_found", ipc_errors.TARGET_NOT_FOUND, "does not exist"),
        (METHOD, {"provider": "demo", "scope": "key", "keyId": "k1", "enabled": False}, "set_enabled", "outcome_unknown", ipc_errors.SUBMIT_OUTCOME_UNKNOWN, "confirmed"),
        ("user.provider.login", {"provider": "demo", "kind": "api-key", "secret": "k"}, "import_key", "unknown_preset", ipc_errors.TARGET_NOT_FOUND, "preset"),
        ("user.provider.login", {"provider": "demo", "kind": "api-key", "secret": "k", "new": True}, "import_key", "already_configured", ipc_errors.MODEL_CONFIGURATION_CONFLICT, "configured"),
        ("user.provider.login", {"provider": "demo", "kind": "api-key", "secret": "k"}, "import_key", "invalid_key", ipc_errors.INVALID_ARGUMENT, "API key"),
        ("user.provider.login", {"provider": "demo", "kind": "subscription"}, "begin", "account_discovery_disabled", ipc_errors.MODEL_AUTH_UNAVAILABLE, "discovery"),
        ("user.provider.login", {"provider": "demo", "kind": "subscription"}, "begin", "managed_provider", ipc_errors.MODEL_CONFIGURATION_CONFLICT, "service grant"),
        ("user.provider.login", {"provider": "demo", "kind": "subscription"}, "begin", "request_refused", ipc_errors.MODEL_UPSTREAM_ERROR, "refused"),
    ],
)
def test_set_enabled_and_login_error_mappings(method, params, port_attr, reason, expected_code, expected_text):
    def refuse(*args, **kwargs):
        raise ModelProviderError(reason)

    app = SimpleNamespace(provider_accounts=SimpleNamespace(**{port_attr: refuse}))
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params, trusted_message_origin="ipc")
    assert caught.value.code == expected_code and expected_text in str(caught.value)
