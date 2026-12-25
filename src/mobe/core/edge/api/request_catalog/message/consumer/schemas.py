"""Legacy-compatible parameter, result and error-data schemas for consumers.

IPC parameter admission remains with the authoritative application handlers.
Result envelopes are closed at their producer boundary, while nested origin
objects remain open producer-owned JSON data.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.kernel import ipc_errors, message_limits

ANY_JSON = {"type": ["string", "number", "boolean", "null", "array", "object"]}
STRING = {"type": "string"}
INTEGER = {"type": "integer"}
NON_NEGATIVE_INTEGER = {"type": "integer", "minimum": 0}
NULL_STRING = {"type": ["string", "null"]}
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


def params_schema(properties: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": dict(properties),
        "additionalProperties": ANY_JSON,
    }


COMMON_PARAMS = {
    "actor": ANY_JSON,
    "from": ANY_JSON,
    "sessionRef": ANY_JSON,
    "onBehalfOf": ANY_JSON,
}
PENDING_LIST_PARAMS = params_schema({**COMMON_PARAMS, "fetched": ANY_JSON})
PENDING_WAIT_PARAMS = params_schema(
    {**COMMON_PARAMS, "knownMessageIds": ANY_JSON, "holdMs": ANY_JSON}
)
MESSAGE_ID_PARAMS = params_schema({**COMMON_PARAMS, "messageId": ANY_JSON})
REPLY_PARAMS = params_schema(
    {
        **COMMON_PARAMS,
        "messageId": ANY_JSON,
        "summary": ANY_JSON,
        "message": ANY_JSON,
        "mentions": ANY_JSON,
        "noMention": ANY_JSON,
        "resourcePaths": ANY_JSON,
    }
)
OUTBOX_PRUNE_PARAMS = params_schema({"dryRun": ANY_JSON})

PENDING_ROW = object_schema(
    {
        "messageId": STRING,
        "deliveryId": STRING,
        "conversationId": STRING,
        "from": STRING,
        "to": STRING,
        "intent": STRING,
        "kind": {"enum": ["message", "notice"]},
        "summary": NULL_STRING,
        "bodyBytes": NON_NEGATIVE_INTEGER,
        "origin": OPEN_OBJECT,
    },
    (
        "messageId",
        "deliveryId",
        "conversationId",
        "from",
        "to",
        "intent",
        "kind",
        "summary",
        "bodyBytes",
        "origin",
    ),
)
PENDING_LIST_RESULT = object_schema(
    {
        "ok": {"const": True},
        "messages": {"type": "array", "items": PENDING_ROW},
        "daemonEpoch": STRING,
    },
    ("ok", "messages", "daemonEpoch"),
)
PENDING_WAIT_RESULT = object_schema(
    {
        "ok": {"const": True},
        "changed": {"type": "boolean"},
        "held": {"type": "boolean"},
        "daemonEpoch": STRING,
    },
    ("ok", "changed", "held", "daemonEpoch"),
)
READ_BODY_RESULT = object_schema(
    {
        "ok": {"const": True},
        "messageId": STRING,
        "conversationId": STRING,
        "from": STRING,
        "to": STRING,
        "intent": STRING,
        "summary": NULL_STRING,
        "message": STRING,
        "bodyBytes": NON_NEGATIVE_INTEGER,
        "origin": OPEN_OBJECT,
        "pending": {"type": "boolean"},
        "fetched": {"type": "boolean"},
    },
    (
        "ok",
        "messageId",
        "conversationId",
        "from",
        "to",
        "intent",
        "summary",
        "message",
        "bodyBytes",
        "origin",
        "pending",
        "fetched",
    ),
)
SETTLE_HINT_RESULT = object_schema(
    {
        "ok": {"const": True},
        "messageId": STRING,
        "hint": {"enum": ["ack", "keep"]},
        "pending": {"type": "boolean"},
    },
    ("ok", "messageId", "hint", "pending"),
)
ACK_RESULT = object_schema(
    {
        "ok": {"type": "boolean"},
        "messageId": STRING,
        "acknowledged": {"type": "boolean"},
        "code": {
            "enum": [ipc_errors.MESSAGE_ACK_UNAVAILABLE, "MESSAGE_ALREADY_SETTLED"]
        },
    },
    ("ok", "messageId", "acknowledged"),
)
REPLY_RESULT = object_schema(
    {
        "ok": {"type": "boolean"},
        "messageId": STRING,
        "replyMessageId": STRING,
        "replied": {"type": "boolean"},
        "acknowledged": {"type": "boolean"},
        "queued": {"type": "boolean"},
        "code": {
            "enum": [
                "REPLY_ALREADY_SUBMITTED",
                "REPLY_SETTLEMENT_PENDING",
                "REPLY_DELIVERY_PENDING",
                "DELIVERY_RETRY_EXHAUSTED",
                "TTL_EXPIRED",
                ipc_errors.TARGET_UNRESOLVED,
                ipc_errors.MESSAGE_ACK_UNAVAILABLE,
                "MESSAGE_ALREADY_SETTLED",
            ]
        },
        "retryable": {"type": "boolean"},
        "settled": {"type": "boolean"},
        "hint": STRING,
    },
    ("ok", "messageId", "replyMessageId", "replied", "acknowledged", "queued"),
)
PRUNED_ROW = object_schema(
    {
        "messageId": STRING,
        "recipient": STRING,
        "reason": STRING,
        "createdAtMs": INTEGER,
        "attempts": NON_NEGATIVE_INTEGER,
    },
    ("messageId", "recipient", "reason", "createdAtMs", "attempts"),
)
OUTBOX_PRUNE_RESULT = object_schema(
    {
        "ok": {"const": True},
        "dryRun": {"type": "boolean"},
        "pruned": {"type": "array", "items": PRUNED_ROW},
        "prunedCount": NON_NEGATIVE_INTEGER,
        "remainingCount": NON_NEGATIVE_INTEGER,
    },
    ("ok", "dryRun", "pruned", "prunedCount", "remainingCount"),
)

INVALID_ARGUMENT_DATA = object_schema({"sender": STRING})
REPLY_INVALID_ARGUMENT_DATA = object_schema({"sender": STRING, **message_limits.REFUSAL_PROPERTIES})
CLAIMED_IDENTITY_DATA = object_schema({"claimedIdentity": STRING}, ("claimedIdentity",))
SENDER_DATA = object_schema({"sender": STRING}, ("sender",))
AMBIGUOUS_TARGET_DATA = {
    **object_schema(
        {
            "target": STRING,
            "alias": STRING,
            "kind": STRING,
            "candidates": {"type": "array", "items": STRING},
        },
        ("candidates",),
    ),
    "oneOf": [
        {"type": "object", "required": ["target"]},
        {"type": "object", "required": ["alias", "kind"]},
    ],
}
MESSAGE_BODY_UNAVAILABLE_DATA = object_schema({"messageId": STRING}, ("messageId",))
TARGET_DATA = object_schema({"target": STRING}, ("target",))
CONVERSATION_DATA = object_schema({"conversationId": STRING}, ("conversationId",))
SUMMARY_REQUIRED_DATA = {
    **object_schema(
        {
            "field": {"const": "summary"},
            "reason": STRING,
            "summaryBytes": NON_NEGATIVE_INTEGER,
            "maxBytes": NON_NEGATIVE_INTEGER,
        }
    ),
    "oneOf": [
        {
            "type": "object",
            "required": ["field", "reason", "maxBytes"],
        },
        {
            "type": "object",
            "required": ["summaryBytes", "maxBytes"],
        },
    ],
}
