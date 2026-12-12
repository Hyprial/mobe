"""Producer-backed schemas for the workflow state and history status IPC methods."""

from __future__ import annotations

from .control_schemas import (
    ANY_JSON,
    BOOLEAN,
    CALLER,
    INTEGER,
    OPEN_ARRAY,
    OPEN_OBJECT,
    STATUS,
    STRING,
    object_schema,
    params_schema,
)

_NULL_STRING = {"type": ["string", "null"]}
_SQL_SCALAR = {"type": ["string", "number", "null"]}

RUN_ID_PARAMS = params_schema({"runId": ANY_JSON, **CALLER}, ("runId",))
NODE_INSPECT_PARAMS = params_schema(
    {
        "runId": ANY_JSON,
        "target": ANY_JSON,
        "graphId": ANY_JSON,
        "nodeId": ANY_JSON,
        "requestId": ANY_JSON,
        **CALLER,
    },
    ("runId", "target"),
)

STATUS_RESULT = STATUS

_INSPECT_DELIVERY = object_schema(
    {"deliveryId": STRING, "requestId": STRING, "actor": STRING},
    ("deliveryId", "requestId", "actor"),
)
_INSPECT_PROGRESS = object_schema(
    {
        "events": {"type": "array", "items": OPEN_OBJECT},
        "gaps": BOOLEAN,
        "truncated": BOOLEAN,
    },
    ("events", "gaps", "truncated"),
)
_INSPECT_RESULTS = object_schema(
    {
        "replies": OPEN_ARRAY,
        "evidenceRef": _NULL_STRING,
        "outputText": STRING,
    },
    ("replies", "evidenceRef"),
)
_LOCAL_INSPECT_RESULT = object_schema(
    {
        "schemaVersion": {"const": 2},
        "backend": {"const": "pac"},
        "graphId": STRING,
        "runId": STRING,
        "target": STRING,
        "node": OPEN_OBJECT,
        "sender": STRING,
        "owner": STRING,
        "tracking": OPEN_OBJECT,
        "conversationId": STRING,
        "observedAt": INTEGER,
        "daemonEpoch": STRING,
        "requestId": _NULL_STRING,
        "flag": BOOLEAN,
        "reasonRef": _NULL_STRING,
        "deliveries": {"type": "array", "items": _INSPECT_DELIVERY},
        "identityAvailable": BOOLEAN,
        "progress": _INSPECT_PROGRESS,
        "results": _INSPECT_RESULTS,
        "roster": OPEN_OBJECT,
        "rosterDigest": STRING,
        "workerCleanup": ANY_JSON,
    },
    (
        "schemaVersion",
        "backend",
        "graphId",
        "runId",
        "target",
        "node",
        "sender",
        "owner",
        "tracking",
        "conversationId",
        "observedAt",
        "daemonEpoch",
        "requestId",
        "flag",
        "reasonRef",
        "deliveries",
        "identityAvailable",
        "progress",
        "results",
    ),
)
_REMOTE_INSPECT_REACHABLE = object_schema(
    {
        "ok": {"const": True},
        "graphId": STRING,
        "node": OPEN_OBJECT,
        "requestId": _NULL_STRING,
        "state": STRING,
        "sender": STRING,
        "current": BOOLEAN,
        "return": OPEN_OBJECT,
    },
    (
        "ok",
        "graphId",
        "node",
        "requestId",
        "state",
        "sender",
        "current",
        "return",
    ),
)
_REMOTE_INSPECT_UNAVAILABLE = object_schema(
    {
        "ok": {"const": True},
        "graphId": STRING,
        "requestId": STRING,
        "current": {"type": "null"},
        "authorityAvailable": {"const": False},
        "return": OPEN_OBJECT,
    },
    (
        "ok",
        "graphId",
        "requestId",
        "current",
        "authorityAvailable",
        "return",
    ),
)
NODE_INSPECT_RESULT = {
    "type": "object",
    "properties": {},
    "additionalProperties": ANY_JSON,
    "oneOf": [
        _LOCAL_INSPECT_RESULT,
        _REMOTE_INSPECT_REACHABLE,
        _REMOTE_INSPECT_UNAVAILABLE,
    ],
}

_HISTORY_DELIVERY = object_schema(
    {
        "deliveryId": _SQL_SCALAR,
        "actor": _SQL_SCALAR,
        "targetRef": _SQL_SCALAR,
    },
    ("deliveryId", "actor", "targetRef"),
)
_HISTORY_TARGET = {
    "type": "object",
    "properties": {
        "conversationId": _SQL_SCALAR,
        "replyExcerpt": _SQL_SCALAR,
        "deadlineMs": _SQL_SCALAR,
        "extendCount": _SQL_SCALAR,
    },
    "required": [
        "conversationId",
        "replyExcerpt",
        "deadlineMs",
        "extendCount",
    ],
    "additionalProperties": _SQL_SCALAR,
}
HISTORY_STATUS_RESULT = {
    "type": "object",
    "properties": {
        "createdAtMs": _SQL_SCALAR,
        "deliveries": {"type": "array", "items": _HISTORY_DELIVERY},
        "runId": STRING,
        "backend": {"const": "legacy-archive"},
        "readOnly": {"const": True},
        "targets": {"type": "array", "items": _HISTORY_TARGET},
        "priorState": _SQL_SCALAR,
        "cutoverReason": _NULL_STRING,
    },
    "required": [
        "createdAtMs",
        "deliveries",
        "runId",
        "backend",
        "readOnly",
        "targets",
        "priorState",
        "cutoverReason",
    ],
    "additionalProperties": _SQL_SCALAR,
}

PRINCIPAL_DATA = object_schema({"cause": STRING}, ("cause",))
