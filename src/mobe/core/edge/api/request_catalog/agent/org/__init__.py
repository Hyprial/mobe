"""Daemon Request contracts for Agent visibility in organizations."""

from collections.abc import Mapping
from functools import partial
from typing import Any

from mobe.core.edge.api.ports import AgentPort
from mobe.identity import AgentError
from mobe.kernel import HttpBinding, IdempotencySpec, IdentityBinding, MethodError, MethodSpec, ipc_errors


def _object(properties: dict[str, Any], *required: str) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


_TEXT = {"type": "string", "minLength": 1}
_SPACE = {"type": "string", "format": "uuid"}
_AGENT = {"type": "string", "pattern": r"^a\.[a-z2-7]{26}$"}
_ORG = {"org": _TEXT, "spaceId": _SPACE}
_CHANGED = {"type": "boolean"}


def _spec(action: str, *, listed: bool | None) -> MethodSpec:
    mutates = listed is not None
    params = _object({"name": _TEXT, "org": _TEXT}, "name", "org") if mutates else _object({"name": _TEXT}, "name")
    if listed is True:
        params["properties"]["management"] = _object(
            {"orgId": _TEXT, "agentId": _AGENT, "selectionRevision": _TEXT},
            "orgId", "agentId", "selectionRevision",
        )
    row = _object({**_ORG, "listed": {"type": "boolean"}}, "org", "spaceId", "listed")
    if mutates:
        result = _object(
            {"agentId": _AGENT, **_ORG, "listed": {"const": listed, "type": "boolean"}, "changed": _CHANGED},
            "agentId", "org", "spaceId", "listed", "changed",
        )
    else:
        result = _object({"agentId": _AGENT, "orgs": {"type": "array", "items": row}}, "agentId", "orgs")
    invalid = _object({"candidates": {"type": "array", "items": _SPACE}}, "candidates") if mutates else None
    unavailable = {"retryable": {"const": True, "type": "boolean"}}
    if mutates:
        unavailable["outcomeUnknown"] = {"const": True, "type": "boolean"}
    errors = (
        MethodError(ipc_errors.INVALID_ARGUMENT, invalid, "Invalid input or ambiguous organization name."),
        MethodError(ipc_errors.AGENT_NOT_FOUND, description="The Agent is unknown."),
        MethodError(
            ipc_errors.AGENT_NOT_ON_THIS_DEVICE, _object({"deviceId": _TEXT}, "deviceId"),
            "The Agent is on another device belonging to the owner. The ID is included if exactly one device matches.",
        ),
        MethodError(ipc_errors.ORG_SPACE_NOT_JOINED, description="Organization membership is not active."),
        MethodError(
            ipc_errors.SERVICE_UNAVAILABLE, _object(unavailable, "retryable"),
            "Read the original listing if outcomeUnknown is true. Otherwise retry when settings are available."
            if mutates else "Settings or membership are unavailable, or transferred settings still await adoption. Retry later.",
        ),
        MethodError(ipc_errors.ORG_ACTOR_TIMEOUT, description="The organization actor did not reply in time."),
        MethodError(ipc_errors.LOCAL_OPERATOR_REQUIRED, description="This operation requires local IPC."),
        MethodError(AgentError.code, description="The local Agent registry could not be read."),
    )
    if listed is True:
        errors += (MethodError(
            ipc_errors.CALLER_NOT_AUTHORIZED,
            description="The organization selection, original organization, owner or local Agent changed.",
        ),)
    retry = "never" if mutates else "safe"
    return MethodSpec(
        name=f"agent.org.{action}", owner="daemon.agent", params_schema=params, result_schema=result, errors=errors,
        mode="unary", mutates=mutates, retry=retry, audience=("local-operator",), http_exposed=True,
        http_binding=HttpBinding(IdentityBinding("none")), confirmation="none",
        idempotency=IdempotencySpec(mode=retry, scope="agent-org-listing"),
    )


def _handle(
    app: AgentPort, params: Mapping[str, Any], *, listed: bool | None, trusted_message_origin: str | None = None,
) -> dict[str, Any]:
    ipc_errors.require_local_operator(trusted_message_origin, "Agent organization listing requires a local operator.")
    return app.agent_org_listing(params, listed=listed)


BINDINGS = tuple(
    (_spec(action, listed=listed), partial(_handle, listed=listed))
    for action, listed in (("list", None), ("remove", False), ("add", True))
)
