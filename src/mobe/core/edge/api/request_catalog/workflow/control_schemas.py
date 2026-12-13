"""Producer-backed schemas for the remaining workflow IPC controls."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.kernel import ipc_errors

ANY_JSON = {"type": ["string", "number", "boolean", "null", "array", "object"]}
STRING = {"type": "string"}
INTEGER = {"type": "integer"}
BOOLEAN = {"type": "boolean"}
OPEN_OBJECT = {"type": "object", "properties": {}, "additionalProperties": ANY_JSON}
OPEN_ARRAY = {"type": "array", "items": ANY_JSON}


def object_schema(properties: Mapping[str, Any], required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": dict(properties),
        "required": list(required),
        "additionalProperties": False,
    }


def params_schema(properties: Mapping[str, Any], required: tuple[str, ...]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": dict(properties),
        "required": list(required),
        "additionalProperties": ANY_JSON,
    }


CALLER = {"actor": ANY_JSON, "sessionRef": ANY_JSON}
DISPATCH_PARAMS = params_schema({"tier": ANY_JSON, "name": ANY_JSON}, ("tier", "name"))
REMOTE_CURRENT_PARAMS = params_schema({"messageId": ANY_JSON}, ("messageId",))
WORKER_PARAMS = params_schema(
    {"graphId": ANY_JSON, "actorName": ANY_JSON, **CALLER}, ("graphId", "actorName")
)
START_PARAMS = params_schema(
    {"yaml": ANY_JSON, "operationKey": ANY_JSON, **CALLER}, ("yaml",)
)
PLAN_PARAMS = params_schema({"yaml": ANY_JSON, **CALLER}, ("yaml",))
EXPANSION_PLAN_PARAMS = params_schema(
    {"graphId": ANY_JSON, "nodeId": ANY_JSON, "yaml": ANY_JSON, **CALLER},
    ("graphId", "nodeId", "yaml"),
)
OUTCOME_PARAMS = params_schema(
    {
        "graphId": ANY_JSON,
        "nodeId": ANY_JSON,
        "requestId": ANY_JSON,
        "reasonRef": ANY_JSON,
        "outputText": ANY_JSON,
        "expansion": ANY_JSON,
        **CALLER,
    },
    ("graphId", "nodeId", "requestId", "reasonRef"),
)

_EVENT = object_schema(
    {
        "eventId": STRING,
        "graphId": STRING,
        "nodeId": STRING,
        "action": {"const": "set"},
        "actor": STRING,
        "at": INTEGER,
        "version": INTEGER,
    },
    ("eventId", "graphId", "nodeId", "action", "actor", "at", "version"),
)
_EDGE = object_schema({"from": STRING, "to": STRING, "kind": STRING}, ("from", "to", "kind"))
_NODE = {
    "type": "object",
    "properties": {},
    "additionalProperties": ANY_JSON,
}
_STATUS_PROPERTIES = {
    "runId": STRING,
    "graphId": STRING,
    "backend": {"const": "pac"},
    "name": STRING,
    "state": STRING,
    "onFailure": STRING,
    "sender": STRING,
    "createdAtMs": INTEGER,
    "closedAtMs": {"type": ["integer", "null"]},
    "nodes": {"type": "array", "items": _NODE},
    "edges": {"type": "array", "items": _EDGE},
    "reasonRef": {"type": ["string", "null"]},
    "parentGraphId": STRING,
    "parentNodeId": STRING,
    "roster": OPEN_OBJECT,
    "rosterDigest": STRING,
    "workerCleanup": ANY_JSON,
}
_STATUS_REQUIRED = (
    "runId", "graphId", "backend", "name", "state", "onFailure", "sender",
    "createdAtMs", "closedAtMs", "nodes", "edges", "reasonRef",
)
STATUS = object_schema(_STATUS_PROPERTIES, _STATUS_REQUIRED)
STATUS_WITH_PRINCIPAL = object_schema(
    {**_STATUS_PROPERTIES, "actingPrincipal": STRING}, (*_STATUS_REQUIRED, "actingPrincipal")
)
START_RESULT = object_schema(
    {"graphId": STRING, "runId": STRING, "backend": {"const": "pac"},
     "state": STRING, "actingPrincipal": STRING},
    ("graphId", "runId", "backend", "state", "actingPrincipal"),
)

DISPATCH_RESULT = object_schema(
    {"ok": {"const": True}, "tier": STRING, "candidates": OPEN_ARRAY,
     "probes": OPEN_ARRAY, "selected": OPEN_OBJECT, "probed": BOOLEAN},
    ("ok", "tier", "candidates", "probes", "selected", "probed"),
)
REMOTE_CURRENT_RESULT = {
    "oneOf": [
        object_schema({"current": BOOLEAN}, ("current",)),
        object_schema({"ok": {"const": True}, "current": BOOLEAN}, ("ok", "current")),
    ],
    "type": "object",
    "properties": {},
    "additionalProperties": ANY_JSON,
}
PLAN_RESULT = object_schema({"ok": {"const": True}, "plan": OPEN_OBJECT}, ("ok", "plan"))
EXPANSION_RESULT = object_schema(
    {"ok": {"const": True}, "graphId": STRING, "nodeId": STRING,
     "expansionDigest": STRING, "deadlineMs": INTEGER, "effectiveLimits": OPEN_OBJECT,
     "plan": OPEN_OBJECT, "warnings": {"type": "array", "items": STRING}},
    ("ok", "graphId", "nodeId", "expansionDigest", "deadlineMs", "effectiveLimits", "plan", "warnings"),
)

_COMPLETE_LOCAL = object_schema(
    {"ok": {"const": True}, "event": _EVENT, "actingPrincipal": STRING},
    ("ok", "event", "actingPrincipal"),
)
_COMPLETE_AUTHORITY = object_schema(
    {"ok": {"const": True}, "event": _EVENT, "notifications": OPEN_ARRAY,
     "delivered": INTEGER, "undelivered": INTEGER, "deliveryPending": BOOLEAN,
     "actingPrincipal": STRING},
    ("ok", "event", "notifications", "delivered", "undelivered", "deliveryPending", "actingPrincipal"),
)
_COMPLETE_AUTHORITY_EXPANSION = object_schema(
    {"ok": {"const": True}, "event": _EVENT, "notifications": OPEN_ARRAY,
     "delivered": INTEGER, "undelivered": INTEGER, "deliveryPending": BOOLEAN,
     "childGraphId": STRING, "expansionDigest": STRING, "actingPrincipal": STRING},
    ("ok", "event", "notifications", "delivered", "undelivered", "deliveryPending",
     "childGraphId", "expansionDigest", "actingPrincipal"),
)
_COMPLETE_REPLAY_EXPANSION = object_schema(
    {"ok": {"const": True}, "eventId": STRING, "requestId": STRING, "event": _EVENT,
     "childGraphId": STRING, "expansionDigest": STRING, "actingPrincipal": STRING},
    ("ok", "eventId", "requestId", "event", "childGraphId", "expansionDigest", "actingPrincipal"),
)
_REMOTE_PENDING = object_schema(
    {"ok": {"const": True}, "requestId": STRING, "returnState": {"const": "pending"}, "actingPrincipal": STRING},
    ("ok", "requestId", "returnState", "actingPrincipal"),
)
_REMOTE_ACCEPTED_FAIL = object_schema(
    {"ok": {"const": True}, "requestId": STRING, "returnState": {"const": "accepted"}, "actingPrincipal": STRING},
    ("ok", "requestId", "returnState", "actingPrincipal"),
)
_REMOTE_ACCEPTED_COMPLETE = object_schema(
    {"ok": {"const": True}, "eventId": STRING, "requestId": STRING, "event": _EVENT,
     "returnState": {"const": "accepted"}, "actingPrincipal": STRING},
    ("ok", "eventId", "requestId", "event", "returnState", "actingPrincipal"),
)
_REMOTE_ACCEPTED_COMPLETE_EXPANSION = object_schema(
    {"ok": {"const": True}, "eventId": STRING, "requestId": STRING, "event": _EVENT,
     "returnState": {"const": "accepted"}, "childGraphId": STRING,
     "expansionDigest": STRING, "actingPrincipal": STRING},
    ("ok", "eventId", "requestId", "event", "returnState", "childGraphId", "expansionDigest", "actingPrincipal"),
)
_REPLAY = object_schema(
    {"ok": {"const": True}, "requestId": STRING, "actingPrincipal": STRING},
    ("ok", "requestId", "actingPrincipal"),
)
COMPLETE_RESULTS = [_COMPLETE_LOCAL, _COMPLETE_AUTHORITY, _COMPLETE_AUTHORITY_EXPANSION,
                    _COMPLETE_REPLAY_EXPANSION, _REMOTE_PENDING, _REMOTE_ACCEPTED_COMPLETE,
                    _REMOTE_ACCEPTED_COMPLETE_EXPANSION]
FAIL_RESULTS = [STATUS_WITH_PRINCIPAL, _REPLAY, _REMOTE_PENDING, _REMOTE_ACCEPTED_FAIL]

SENDER_DATA = object_schema({"sender": STRING}, ("sender",))
PRINCIPAL_DATA = object_schema(
    {"cause": {"enum": [ipc_errors.CALLER_NOT_AUTHORIZED, ipc_errors.INVALID_ARGUMENT]}}, ("cause",)
)
EXPANSION_ERROR_DATA = object_schema({"field": STRING, "reason": STRING}, ("field", "reason"))
WORKTREE_BASE_DATA = object_schema({"stage": {"const": "base-resolution"}}, ("stage",))
CORRELATION_DATA = object_schema({"correlationId": STRING}, ("correlationId",))
FLAG_NOT_OWNER_DATA = object_schema({"nodeId": STRING, "owner": STRING, "actor": STRING}, ("nodeId", "owner", "actor"))
PRINCIPAL_SHAPE_DATA = object_schema({"principal": STRING}, ("principal",))
DISPATCH_ROLE_DATA = object_schema({"target": STRING, "role": STRING}, ("target", "role"))
_CANDIDATES = {"type": "array", "items": STRING}
AMBIGUOUS_TARGET_DATA = {
    **OPEN_OBJECT,
    "oneOf": [
        object_schema({"target": STRING, "candidates": _CANDIDATES}, ("target", "candidates")),
        object_schema(
            {"alias": STRING, "kind": STRING, "candidates": _CANDIDATES},
            ("alias", "kind", "candidates"),
        ),
    ],
}
TARGET_UNRESOLVED_DATA = {
    **OPEN_OBJECT,
    "oneOf": [
        object_schema({"target": STRING}, ("target",)),
        object_schema({"alias": STRING, "kind": STRING}, ("alias", "kind")),
    ],
}
