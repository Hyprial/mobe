"""Producer-shaped params, results and error data for routine control."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

ANY_JSON = {"type": ["string", "number", "boolean", "null", "array", "object"]}
STRING = {"type": "string"}
OPEN_OBJECT = {"type": "object", "additionalProperties": ANY_JSON}


def object_schema(
    properties: Mapping[str, Any], required: tuple[str, ...] = ()
) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": dict(properties),
        "required": list(required),
        "additionalProperties": False,
    }


def object_union(*branches: dict[str, Any]) -> dict[str, Any]:
    properties = {
        name: ANY_JSON for branch in branches for name in branch["properties"]
    }
    return {**object_schema(properties), "oneOf": list(branches)}


def params_schema(
    properties: Mapping[str, Any], required: tuple[str, ...] = ()
) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": dict(properties),
        "required": list(required),
        "additionalProperties": ANY_JSON,
    }


CALLER_PARAMS = {"actor": ANY_JSON, "sessionRef": ANY_JSON}
ADD_PARAMS = params_schema(
    {**CALLER_PARAMS, "yaml": ANY_JSON, "operationId": ANY_JSON}, ("yaml",)
)
REMOVE_PARAMS = params_schema(
    {**CALLER_PARAMS, "name": ANY_JSON, "operationId": ANY_JSON}, ("name",)
)
SET_PARAMS = params_schema(
    {**CALLER_PARAMS, "name": ANY_JSON, "yaml": ANY_JSON}, ("name", "yaml")
)

_ADDED = object_schema(
    {
        "name": STRING,
        "enabled": {"type": "boolean"},
        "intervalSeconds": {"type": "number"},
        "nextDueMs": {"type": "integer"},
        "coordinator": OPEN_OBJECT,
    },
    ("name", "enabled", "intervalSeconds", "nextDueMs"),
)
_IN_FLIGHT = object_schema(
    {"taskUuid": STRING, "runId": STRING, "target": STRING},
    ("taskUuid", "runId", "target"),
)
_SCHEDULE_EVENT = object_schema(
    {
        "routine": STRING,
        "slot_ms": {"type": "integer"},
        "disposition": STRING,
        "count": {"type": "integer"},
        "reason": STRING,
        "recorded_at_ms": {"type": "integer"},
    },
    ("routine", "slot_ms", "disposition", "count", "reason", "recorded_at_ms"),
)
_STATUS_FIELDS = {
    "name": STRING,
    "owner": STRING,
    "enabled": {"type": "boolean"},
    "nextDueMs": {"type": "integer"},
    "sourceErrorStreak": {"type": "integer"},
    "outcomes": {"type": "array", "items": STRING},
    "registrationId": {"type": ["string", "null"]},
    "mode": {"enum": ["source", "scheduled"]},
    "role": {"enum": ["execute", "plan", "review", "dispatch"]},
    "actor": STRING,
    "actorOwnership": {"enum": ["borrowed", "routine", "external"]},
    "launch": {"type": ["object", "null"], "additionalProperties": ANY_JSON},
    "overlap": {"enum": ["skip", None]},
    "missedPeriods": {"enum": ["skip", None]},
    "inFlight": {"type": "array", "items": _IN_FLIGHT},
    "scheduleEvents": {"type": "array", "items": _SCHEDULE_EVENT},
}
_RECOVERED_ADD = {
    **object_schema(
        {
            **_STATUS_FIELDS,
            "produces": STRING,
            "readable": {"const": False},
            "schemaError": STRING,
            "quarantined": {"const": True},
            "quarantineReason": STRING,
            "coordinator": OPEN_OBJECT,
        },
        tuple(_STATUS_FIELDS),
    ),
    "dependentRequired": {
        "readable": ["schemaError"],
        "schemaError": ["readable"],
        "quarantined": ["quarantineReason"],
        "quarantineReason": ["quarantined"],
    },
}
ADD_RESULT = {
    **object_schema({**_ADDED["properties"], **_RECOVERED_ADD["properties"]}),
    "oneOf": [_ADDED, _RECOVERED_ADD],
}
REMOVE_RESULT = object_schema(
    {"name": STRING, "removed": {"type": "boolean"}, "coordinator": OPEN_OBJECT},
    ("removed",),
)
SET_RESULT = object_schema(
    {"name": STRING, "enabled": {"type": "boolean"}}, ("name", "enabled")
)

INVALID_ARGUMENT_DATA = object_schema({"sender": STRING})
PRINCIPAL_DATA = object_schema({"cause": STRING}, ("cause",))
DISPATCH_ROLE_DATA = object_schema(
    {"target": STRING, "role": STRING}, ("target", "role")
)
SENDER_DATA = object_schema({"sender": STRING}, ("sender",))
LAST_BINDING_DATA = object_schema(
    {"routine": STRING, "actor": STRING}, ("routine", "actor")
)
ALIAS_PROPERTIES = {
    "target": STRING,
    "alias": STRING,
    "kind": STRING,
    "candidates": {"type": "array", "items": STRING},
}
AMBIGUOUS_TARGET_DATA = {
    **object_schema(ALIAS_PROPERTIES),
    "anyOf": [
        {"type": "object", "required": ["target", "candidates"]},
        {"type": "object", "required": ["alias", "kind"]},
    ],
}
TARGET_UNRESOLVED_DATA = {
    **object_schema(ALIAS_PROPERTIES),
    "anyOf": [
        {"type": "object", "required": ["target"]},
        {"type": "object", "required": ["alias", "kind"]},
    ],
}
