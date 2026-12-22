"""Delegate rebind and migration declarations to their authoritative handler."""

from collections.abc import Mapping
from typing import Any

from mobe.core.edge.api.ports import AgentPort
from mobe.kernel import DaemonRequestError, ipc_errors

from ...registry import BoundMethod
from ..entity import call_with_legacy_agent_errors
from .specs import EXECUTE_SPEC, PREFLIGHT_SPEC, REBIND_SPEC, ROLLBACK_SPEC


def _call(app: AgentPort, method: str, params: Mapping[str, Any]):
    return call_with_legacy_agent_errors(
        lambda: app.agent_migration_request(method, dict(params))
    )


def admit_rebind(
    app: AgentPort, params: Mapping[str, Any], *, trusted_message_origin=None
):
    if trusted_message_origin == "worker":
        raise DaemonRequestError(
            ipc_errors.CALLER_NOT_AUTHORIZED,
            "config rebind requires local operator IPC",
        )


def rebind(app: AgentPort, params: Mapping[str, Any], *, trusted_message_origin=None):
    return _call(app, "agent.config.rebind", params)


def preflight(app: AgentPort, params: Mapping[str, Any], *, trusted_message_origin=None):
    return _call(app, "agent.migrate.preflight", params)


def execute(app: AgentPort, params: Mapping[str, Any], *, trusted_message_origin=None):
    return _call(app, "agent.migrate.execute", params)


def rollback(app: AgentPort, params: Mapping[str, Any], *, trusted_message_origin=None):
    return _call(app, "agent.migrate.rollback", params)


BINDINGS = (
    BoundMethod(REBIND_SPEC, rebind, preauthorize=admit_rebind),
    BoundMethod(PREFLIGHT_SPEC, preflight),
    BoundMethod(EXECUTE_SPEC, execute),
    BoundMethod(ROLLBACK_SPEC, rollback),
)
