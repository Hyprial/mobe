"""Representative legacy errors and user-agent admission for B1 methods."""

from __future__ import annotations

from typing import Any

import pytest

from mobe.core.app.composition.events import DomainCommandError
from mobe.core.domain.cells.kinds.agent.registry import AgentError, AgentNotFoundError
from mobe.core.domain.cells.user_agent import USER_AGENT_NAME, admin
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.identity import AgentHomeError
from mobe.kernel import DaemonRequestError, ipc_errors

from .support import ADMIN_METHODS, LegacyApp, UserAgentRegistry, params_for

EXPECTED_ERRORS = {
    "agent.get": {"AGENT_NOT_FOUND", "AGENT_ERROR"},
    "agent.readiness": {"AGENT_NOT_FOUND", "AGENT_ERROR"},
    "agent.grant": {
        "STALE_AGENT_GRANT", ipc_errors.DOMAIN_COMMAND_TIMEOUT,
        ipc_errors.PORT_CLOSING, ipc_errors.PORT_OVERLOADED,
    },
    "agent.grants": set(),
    "agent.revoke": {
        "STALE_AGENT_GRANT", ipc_errors.DOMAIN_COMMAND_TIMEOUT,
        ipc_errors.PORT_CLOSING, ipc_errors.PORT_OVERLOADED,
    },
    "agent.unblock": {
        "AGENT_NOT_FOUND", "AGENT_ERROR", ipc_errors.DOMAIN_COMMAND_TIMEOUT,
        ipc_errors.PORT_CLOSING, ipc_errors.PORT_OVERLOADED,
    },
    "agent.restore-policy": set(),
    "agent.restore-threshold": set(),
}


def _binding(name: str):
    binding = METHOD_REGISTRY.get(name)
    assert binding is not None, name
    return binding


def _ua_app() -> LegacyApp:
    return LegacyApp(agents=UserAgentRegistry())


def _targeted_params(method: str) -> dict[str, Any]:
    params = params_for(method)
    for key in ("name", "actor"):
        if key in params:
            params[key] = USER_AGENT_NAME
    return params


@pytest.mark.parametrize("method", ADMIN_METHODS)
def test_invalid_argument_is_declared_and_preserved(method: str) -> None:
    error = DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "legacy invalid argument")
    app = LegacyApp(error=error)
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params_for(method))
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert str(caught.value) == "legacy invalid argument"
    assert caught.value.data is None
    assert app.calls == [(method, params_for(method))]


@pytest.mark.parametrize(
    ("method", "error", "code"),
    [
        ("agent.get", AgentNotFoundError("missing"), "AGENT_NOT_FOUND"),
        ("agent.readiness", AgentNotFoundError("missing"), "AGENT_NOT_FOUND"),
        ("agent.unblock", AgentNotFoundError("missing"), "AGENT_NOT_FOUND"),
        ("agent.get", AgentError("registry failure"), "AGENT_ERROR"),
        ("agent.readiness", AgentError("registry failure"), "AGENT_ERROR"),
        ("agent.unblock", AgentError("registry failure"), "AGENT_ERROR"),
        (
            "agent.readiness", AgentHomeError("io", "worker", "read-receipt"),
            "AGENT_ERROR",
        ),
        (
            "agent.grant", DomainCommandError("STALE_AGENT_GRANT", "stale grant"),
            "STALE_AGENT_GRANT",
        ),
        (
            "agent.revoke", DomainCommandError("STALE_AGENT_GRANT", "stale revoke"),
            "STALE_AGENT_GRANT",
        ),
        *[
            (
                method,
                DomainCommandError(ipc_errors.DOMAIN_COMMAND_TIMEOUT, "not settled"),
                ipc_errors.DOMAIN_COMMAND_TIMEOUT,
            )
            for method in ("agent.grant", "agent.revoke", "agent.unblock")
        ],
        *[
            (method, DomainCommandError(code, "admission refused"), code)
            for method in ("agent.grant", "agent.revoke", "agent.unblock")
            for code in (ipc_errors.PORT_CLOSING, ipc_errors.PORT_OVERLOADED)
        ],
    ],
)
def test_real_legacy_exceptions_keep_their_code(
    method: str, error: BaseException, code: str
) -> None:
    app = LegacyApp(error=error)
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params_for(method))
    assert caught.value.code == code
    assert caught.value.data is None


@pytest.mark.parametrize("method", ADMIN_METHODS)
def test_observed_error_vocabulary_is_declared(method: str) -> None:
    declared = {error.code for error in _binding(method).spec.errors}
    assert {ipc_errors.INVALID_ARGUMENT, *EXPECTED_ERRORS[method]} <= declared


@pytest.mark.parametrize(
    ("method", "target_key"),
    {
        "agent.grant": "actor",
        "agent.unblock": "name",
        "agent.restore-policy": "name",
    }.items(),
)
def test_targeted_mutations_are_refused_before_the_legacy_handler(
    method: str, target_key: str
) -> None:
    spec = _binding(method).spec
    assert admin.refused_target_param(spec) == target_key
    assert ipc_errors.USER_AGENT_IMMUTABLE in {error.code for error in spec.errors}
    app = _ua_app()
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, _targeted_params(method))
    assert caught.value.code == ipc_errors.USER_AGENT_IMMUTABLE
    assert caught.value.data is None
    assert app.calls == []


@pytest.mark.parametrize(
    "method",
    (
        "agent.get", "agent.readiness", "agent.grants", "agent.revoke",
        "agent.restore-threshold",
    ),
)
def test_reads_revoke_and_global_threshold_stay_allowed(method: str) -> None:
    spec = _binding(method).spec
    assert admin.refused_target_param(spec) is None
    assert ipc_errors.USER_AGENT_IMMUTABLE not in {error.code for error in spec.errors}
    app = _ua_app()
    params = _targeted_params(method)
    result = METHOD_REGISTRY.invoke(app, method, params)
    assert result
    assert app.calls == [(method, params)]


@pytest.mark.parametrize("params", [{"list": True}, {"list": True, "name": USER_AGENT_NAME}])
def test_restore_policy_list_read_stays_allowed(params: dict[str, Any]) -> None:
    app = _ua_app()
    result = METHOD_REGISTRY.invoke(app, "agent.restore-policy", params)
    assert result["ok"] is True
    assert result["agents"] == {"worker": "always"}
    assert app.calls == [("agent.restore-policy", params)]


@pytest.mark.parametrize("list_value", [None, False, 0, 1, "true"])
def test_restore_policy_write_is_handler_refused_for_every_non_true_list(
    list_value: Any,
) -> None:
    params: dict[str, Any] = {"name": USER_AGENT_NAME, "policy": "always"}
    if list_value is not None:
        params["list"] = list_value
    app = _ua_app()
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, "agent.restore-policy", params)
    assert caught.value.code == ipc_errors.USER_AGENT_IMMUTABLE
    assert app.calls == []


def test_restore_policy_uses_the_conditional_handler_refusal_lane() -> None:
    assert "agent.restore-policy" in admin.HANDLER_REFUSED
    assert admin.refused_target_param(_binding("agent.restore-policy").spec) == "name"
