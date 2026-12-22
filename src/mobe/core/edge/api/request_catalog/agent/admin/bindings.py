"""Delegate declarations to the authoritative legacy agent handler.

Only restore-policy needs a binding-local user-agent check: its read form is
selected by ``list is True`` and must be exempt before the same legacy call.
"""

from collections.abc import Mapping
from typing import Any

from mobe.core.domain.cells import refuse_legacy_agent_method
from mobe.core.edge.api.ports import AgentPort

from ..entity import call_with_legacy_agent_errors
from .specs import (
    GET_SPEC,
    GRANT_SPEC,
    GRANTS_SPEC,
    READINESS_SPEC,
    RESTORE_POLICY_SPEC,
    RESTORE_THRESHOLD_SPEC,
    REVOKE_SPEC,
    UNBLOCK_SPEC,
)


def _call(app: AgentPort, method: str, params: Mapping[str, Any]):
    return call_with_legacy_agent_errors(
        lambda: app.agent_request(method, dict(params))
    )


def get(app: AgentPort, params: Mapping[str, Any], *, trusted_message_origin=None):
    return _call(app, "agent.get", params)


def readiness(app: AgentPort, params: Mapping[str, Any], *, trusted_message_origin=None):
    return _call(app, "agent.readiness", params)


def grant(app: AgentPort, params: Mapping[str, Any], *, trusted_message_origin=None):
    return _call(app, "agent.grant", params)


def grants(app: AgentPort, params: Mapping[str, Any], *, trusted_message_origin=None):
    return _call(app, "agent.grants", params)


def revoke(app: AgentPort, params: Mapping[str, Any], *, trusted_message_origin=None):
    return _call(app, "agent.revoke", params)


def unblock(app: AgentPort, params: Mapping[str, Any], *, trusted_message_origin=None):
    return _call(app, "agent.unblock", params)


def restore_policy(
    app: AgentPort, params: Mapping[str, Any], *, trusted_message_origin=None
):
    refuse_legacy_agent_method(app, "agent.restore-policy", params)
    return _call(app, "agent.restore-policy", params)


def restore_threshold(
    app: AgentPort, params: Mapping[str, Any], *, trusted_message_origin=None
):
    return _call(app, "agent.restore-threshold", params)


BINDINGS = (
    (GET_SPEC, get),
    (READINESS_SPEC, readiness),
    (GRANT_SPEC, grant),
    (GRANTS_SPEC, grants),
    (REVOKE_SPEC, revoke),
    (UNBLOCK_SPEC, unblock),
    (RESTORE_POLICY_SPEC, restore_policy),
    (RESTORE_THRESHOLD_SPEC, restore_threshold),
)
