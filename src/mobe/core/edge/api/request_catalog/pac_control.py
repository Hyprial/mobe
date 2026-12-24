# Decision record (file header; no inline comments by repository rule):
# - B5b declares the five fenced PAC write methods (pac.flag.set,
#   pac.flag.reset, pac.graph.activate, pac.graph.close, pac.actor.stop) as
#   IPC-only, handler-validated, mutating unary bindings delegating directly
#   to PacControlPort.dispatch_pac_write with shallow-copied dict params.
# - ipc_param_validation="handler" preserves _pac_bound_caller precedence over
#   field-level _required_string checks and legacy open-object parameter shapes.
# - Result schemas close every observed direct, PacGraphAuthority, and
#   RemoteWorkflow receipt alternative at stable fields while leaving dynamic
#   subprojections (notification.plan and node.requires) open-object compatible.
# - pac.graph.close allows active=null for never-activated graphs; pac.flag.set
#   and pac.flag.reset model their distinct direct, authority, and remote
#   receipt shapes as mutually exclusive oneOf branches.
# - Error schemas reuse workflow control data shapes where compatible and model
#   CALLER_NOT_AUTHORIZED cause data from _fence_live_principal_session plus
#   PAC_GRAPH_PENDING correlationId data from PacGraphTimeout.
"""IPC declarations bound to the established PAC write producer."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors

from ..ports.pac.control import PacControlPort
from .workflow.control_schemas import (
    ANY_JSON,
    BOOLEAN,
    CALLER,
    CORRELATION_DATA,
    EXPANSION_ERROR_DATA,
    FLAG_NOT_OWNER_DATA,
    INTEGER,
    OPEN_OBJECT,
    STRING,
    object_schema,
    params_schema,
)

COUNT = {"type": "integer", "minimum": 0}


def _one_of_object(*variants: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {},
        "additionalProperties": ANY_JSON,
        "oneOf": list(variants),
    }


def _event_schema(action: str) -> dict[str, Any]:
    return object_schema(
        {
            "eventId": STRING,
            "graphId": STRING,
            "nodeId": STRING,
            "action": {"const": action},
            "actor": STRING,
            "at": INTEGER,
            "version": INTEGER,
        },
        ("eventId", "graphId", "nodeId", "action", "actor", "at", "version"),
    )


_EVENT_SET = _event_schema("set")
_EVENT_RESET = _event_schema("reset")

_NOTIFICATION = object_schema(
    {
        "eventId": STRING,
        "edge": STRING,
        "kind": {
            "enum": [
                "turn",
                "withdraw",
                "overdue",
                "launch_failed",
                "actor_alert",
            ]
        },
        "recipient": STRING,
        "node": STRING,
        "round": INTEGER,
        "text": STRING,
        "plan": OPEN_OBJECT,
    },
    ("eventId", "edge", "kind", "recipient", "node", "text"),
)
_NOTIFICATIONS = {"type": "array", "items": _NOTIFICATION}

_STAMP = object_schema({"at": INTEGER, "by": STRING}, ("at", "by"))
_EDGE = object_schema(
    {"from": STRING, "to": STRING, "kind": {"enum": ["forward", "back"]}},
    ("from", "to", "kind"),
)
_GRAPH_NODE = object_schema(
    {
        "nodeId": STRING,
        "owner": STRING,
        "briefRef": STRING,
        "kind": {"enum": ["task", "clock", "actor", "end"]},
        "deadlineMs": INTEGER,
        "flag": BOOLEAN,
        "flagSetBy": STRING,
        "flagSetAt": INTEGER,
        "flagReasonRef": STRING,
        "actorName": STRING,
        "launchRef": STRING,
        "requires": OPEN_OBJECT,
        "guardedByNodeId": STRING,
    },
    ("nodeId", "owner", "briefRef", "kind", "flag"),
)


def _graph_result(
    *, active: dict[str, Any], closed: dict[str, Any]
) -> dict[str, Any]:
    return object_schema(
        {
            "ok": {"const": True},
            "graphId": STRING,
            "name": STRING,
            "version": INTEGER,
            "createdBy": STRING,
            "operationKey": STRING,
            "active": active,
            "closed": closed,
            "nodes": {"type": "array", "items": _GRAPH_NODE},
            "edges": {"type": "array", "items": _EDGE},
        },
        (
            "ok",
            "graphId",
            "name",
            "version",
            "createdBy",
            "active",
            "closed",
            "nodes",
            "edges",
        ),
    )


def _flag_direct_result(event_schema: dict[str, Any]) -> dict[str, Any]:
    return object_schema(
        {
            "ok": {"const": True},
            "event": event_schema,
            "notifications": _NOTIFICATIONS,
            "delivered": COUNT,
            "undelivered": COUNT,
            "deliveryError": STRING,
        },
        ("ok", "event", "notifications", "delivered", "undelivered"),
    )


def _flag_authority_result(event_schema: dict[str, Any]) -> dict[str, Any]:
    return object_schema(
        {
            "ok": {"const": True},
            "event": event_schema,
            "notifications": _NOTIFICATIONS,
            "delivered": COUNT,
            "undelivered": COUNT,
            "deliveryPending": BOOLEAN,
        },
        (
            "ok",
            "event",
            "notifications",
            "delivered",
            "undelivered",
            "deliveryPending",
        ),
    )


FLAG_SET_PARAMS = params_schema(
    {
        "graphId": ANY_JSON,
        "nodeId": ANY_JSON,
        "reasonRef": ANY_JSON,
        "expectedRequest": ANY_JSON,
        "outputText": ANY_JSON,
        "expansion": ANY_JSON,
        **CALLER,
    },
    ("actor", "sessionRef", "graphId", "nodeId"),
)
FLAG_RESET_PARAMS = params_schema(
    {
        "graphId": ANY_JSON,
        "nodeId": ANY_JSON,
        "reasonRef": ANY_JSON,
        **CALLER,
    },
    ("actor", "sessionRef", "graphId", "nodeId"),
)
GRAPH_PARAMS = params_schema(
    {"graphId": ANY_JSON, **CALLER},
    ("actor", "sessionRef", "graphId"),
)
ACTOR_STOP_PARAMS = params_schema(
    {"graphId": ANY_JSON, "actorName": ANY_JSON, **CALLER},
    ("actor", "sessionRef", "graphId", "actorName"),
)

FLAG_SET_RESULT = _one_of_object(
    _flag_direct_result(_EVENT_SET),
    _flag_authority_result(_EVENT_SET),
    object_schema(
        {
            "ok": {"const": True},
            "eventId": STRING,
            "requestId": STRING,
            "event": _EVENT_SET,
            "returnState": {"const": "accepted"},
        },
        ("ok", "eventId", "requestId", "event", "returnState"),
    ),
    object_schema(
        {
            "ok": {"const": True},
            "eventId": STRING,
            "requestId": STRING,
            "event": _EVENT_SET,
            "childGraphId": STRING,
            "expansionDigest": STRING,
            "returnState": {"const": "accepted"},
        },
        (
            "ok",
            "eventId",
            "requestId",
            "event",
            "childGraphId",
            "expansionDigest",
            "returnState",
        ),
    ),
    object_schema(
        {
            "ok": {"const": True},
            "requestId": STRING,
            "returnState": {"const": "pending"},
        },
        ("ok", "requestId", "returnState"),
    ),
)

FLAG_RESET_RESULT = _one_of_object(
    _flag_direct_result(_EVENT_RESET),
    _flag_authority_result(_EVENT_RESET),
    object_schema(
        {
            "ok": {"const": True},
            "eventId": STRING,
            "requestId": STRING,
            "event": _EVENT_RESET,
        },
        ("ok", "eventId", "requestId", "event"),
    ),
)

GRAPH_ACTIVATE_RESULT = _graph_result(active=_STAMP, closed={"type": "null"})
GRAPH_CLOSE_RESULT = _graph_result(
    active={"oneOf": [_STAMP, {"type": "null"}]},
    closed=_STAMP,
)
ACTOR_STOP_RESULT = object_schema(
    {
        "ok": {"const": True},
        "graphId": STRING,
        "actorName": STRING,
        "desired": {"const": "down"},
    },
    ("ok", "graphId", "actorName", "desired"),
)

CALLER_NOT_AUTHORIZED_DATA = object_schema(
    {
        "cause": {
            "enum": [
                ipc_errors.INVALID_ARGUMENT,
                ipc_errors.STALE_SESSION,
                ipc_errors.SESSION_SUPERSEDED,
            ]
        }
    },
    ("cause",),
)

COMMON_ERRORS = (
    MethodError(ipc_errors.INVALID_ARGUMENT),
    MethodError(ipc_errors.CALLER_NOT_AUTHORIZED, CALLER_NOT_AUTHORIZED_DATA),
    MethodError(ipc_errors.WORKFLOW_UNAVAILABLE),
    MethodError("PAC_GRAPH_NOT_FOUND"),
    MethodError("PAC_GRAPH_OVERLOADED"),
    MethodError("PAC_GRAPH_PENDING", CORRELATION_DATA),
    MethodError(ipc_errors.DAEMON_RESTORING),
    MethodError(ipc_errors.DAEMON_ERROR),
)

FLAG_NOT_OWNER = MethodError("PAC_FLAG_NOT_OWNER", FLAG_NOT_OWNER_DATA)
EXPANSION_INVALID = MethodError("PAC_EXPANSION_INVALID", EXPANSION_ERROR_DATA)


def _spec(
    name: str,
    params: dict[str, Any],
    result: dict[str, Any],
    errors: tuple[MethodError, ...],
) -> MethodSpec:
    return MethodSpec(
        name=name,
        owner="daemon.pac",
        params_schema=params,
        result_schema=result,
        errors=errors,
        mode="unary",
        mutates=True,
        retry="never",
        audience=("local-operator", "bound-agent"),
        http_exposed=False,
        confirmation="none",
        ipc_param_validation="handler",
        idempotency=IdempotencySpec(mode="never", scope=name),
    )


PAC_FLAG_SET = _spec(
    "pac.flag.set",
    FLAG_SET_PARAMS,
    FLAG_SET_RESULT,
    (
        *COMMON_ERRORS,
        MethodError("PAC_GRAPH_CLOSED"),
        MethodError("PAC_GRAPH_NOT_ACTIVE"),
        FLAG_NOT_OWNER,
        MethodError("PAC_FLAG_ALREADY_SET"),
        MethodError("PAC_EXPANSION_SYSTEM_NODE"),
        EXPANSION_INVALID,
        MethodError("PAC_EXPANSION_ALREADY_BOUND"),
        MethodError("PAC_EXPANSION_POLICY_UNAVAILABLE"),
        MethodError("PAC_PRINCIPAL_SHAPE_INVALID"),
        MethodError("PAC_WORKTREE_PREPARE_FAILED"),
        MethodError("PAC_WORKTREE_IDENTITY_MISMATCH"),
        MethodError("WORKFLOW_ARTIFACT_CHANGED"),
        MethodError("WORKFLOW_ARTIFACT_UNAVAILABLE"),
        MethodError("WORKFLOW_NOT_OWNER"),
        MethodError("WORKFLOW_REQUEST_STALE"),
        MethodError("WORKFLOW_DEADLINE_EXPIRED"),
        MethodError("WORKFLOW_OUTPUT_INVALID"),
        MethodError("WORKFLOW_OPERATION_CONFLICT"),
        MethodError("WORKFLOW_OUTCOME_CONFLICT"),
        MethodError("WORKFLOW_REMOTE_INVALID"),
        MethodError("WORKFLOW_REMOTE_UNAVAILABLE"),
        MethodError("WORKFLOW_REMOTE_OWNER_UNSUPPORTED"),
        MethodError("WORKFLOW_REMOTE_ACTOR_NOT_FOUND"),
        MethodError(ipc_errors.SENDER_UNRESOLVED),
        MethodError(ipc_errors.AMBIGUOUS_TARGET),
        MethodError(ipc_errors.TARGET_UNRESOLVED),
        MethodError(ipc_errors.AGENT_ADDRESS_RETIRED),
        MethodError(ipc_errors.DISPATCH_ROLE_MISMATCH),
        MethodError(ipc_errors.USER_AGENT_IMMUTABLE),
    ),
)

PAC_FLAG_RESET = _spec(
    "pac.flag.reset",
    FLAG_RESET_PARAMS,
    FLAG_RESET_RESULT,
    (
        *COMMON_ERRORS,
        MethodError("PAC_GRAPH_CLOSED"),
        MethodError("PAC_GRAPH_NOT_ACTIVE"),
        FLAG_NOT_OWNER,
        MethodError("PAC_FLAG_NOT_SET"),
        MethodError("PAC_EXPANSION_SYSTEM_NODE"),
        MethodError("PAC_EXPANSION_ALREADY_BOUND"),
        MethodError("WORKFLOW_REQUEST_STALE"),
        MethodError("WORKFLOW_OUTCOME_CONFLICT"),
        MethodError("WORKFLOW_REMOTE_INVALID"),
        MethodError("WORKFLOW_REMOTE_UNAVAILABLE"),
    ),
)

PAC_GRAPH_ACTIVATE = _spec(
    "pac.graph.activate",
    GRAPH_PARAMS,
    GRAPH_ACTIVATE_RESULT,
    (
        *COMMON_ERRORS,
        MethodError("PAC_GRAPH_NOT_OWNER"),
        MethodError("PAC_GRAPH_CLOSED"),
    ),
)

PAC_GRAPH_CLOSE = _spec(
    "pac.graph.close",
    GRAPH_PARAMS,
    GRAPH_CLOSE_RESULT,
    (
        *COMMON_ERRORS,
        MethodError("PAC_GRAPH_NOT_OWNER"),
    ),
)

PAC_ACTOR_STOP = _spec(
    "pac.actor.stop",
    ACTOR_STOP_PARAMS,
    ACTOR_STOP_RESULT,
    (
        *COMMON_ERRORS,
        MethodError("PAC_GRAPH_NOT_OWNER"),
        MethodError("PAC_NODE_NOT_FOUND"),
    ),
)


def _handle_pac_flag_set(
    app: PacControlPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> dict[str, Any]:
    del trusted_message_origin
    return app.dispatch_pac_write("pac.flag.set", dict(params))


def _handle_pac_flag_reset(
    app: PacControlPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> dict[str, Any]:
    del trusted_message_origin
    return app.dispatch_pac_write("pac.flag.reset", dict(params))


def _handle_pac_graph_activate(
    app: PacControlPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> dict[str, Any]:
    del trusted_message_origin
    return app.dispatch_pac_write("pac.graph.activate", dict(params))


def _handle_pac_graph_close(
    app: PacControlPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> dict[str, Any]:
    del trusted_message_origin
    return app.dispatch_pac_write("pac.graph.close", dict(params))


def _handle_pac_actor_stop(
    app: PacControlPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> dict[str, Any]:
    del trusted_message_origin
    return app.dispatch_pac_write("pac.actor.stop", dict(params))


BINDINGS = (
    (PAC_FLAG_SET, _handle_pac_flag_set),
    (PAC_FLAG_RESET, _handle_pac_flag_reset),
    (PAC_GRAPH_ACTIVATE, _handle_pac_graph_activate),
    (PAC_GRAPH_CLOSE, _handle_pac_graph_close),
    (PAC_ACTOR_STOP, _handle_pac_actor_stop),
)
