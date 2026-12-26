"""Which fields of an inbox message are under the shared length limit.

The receiver of a delivery frame and every sender of a new message use this one
list.  Stored rows are never checked with it when they are sent or read.
"""

from __future__ import annotations

import json
from typing import Any

from mobe.kernel import message_limits

_ROW = ("conversation_id", "sender", "recipient", "intent", "idempotency_key", "origin_node")
MESSAGE_FIELDS: dict[str, str] = {
    "message_id": "message_ids",
    **{name: "ids" for name in _ROW},
    "replyTo": "ids",
    "origin.onBehalfOf": "ids",
    "origin.platformMessageId": "ids",
    "origin.sender.platformId": "ids",
    "topic": "names",
    "origin.provider": "names",
    "origin.sender.displayName": "names",
    "mentions": "mentions",
}
_CALLER_NAMES = {
    "message_id": "messageId",
    "conversation_id": "conversationId",
    "sender": "from",
    "recipient": "to",
    "idempotency_key": "idempotencyKey",
    "origin.onBehalfOf": "onBehalfOf",
    "origin.provider": "providerMetadata.provider",
}


def _object(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def message_overflow(message: Any) -> message_limits.Overlong | None:
    """The first field of one inbox message over its limit, or ``None``."""

    try:
        body = _object(json.loads(message.payload))
    except (ValueError, RecursionError):
        body = {}
    origin = _object(body.get("origin"))
    author = _object(origin.get("sender"))
    values = {
        "message_id": message.message_id,
        **{name: getattr(message, name) for name in _ROW},
        "replyTo": body.get("replyTo"),
        "origin.onBehalfOf": origin.get("onBehalfOf"),
        "origin.platformMessageId": origin.get("platformMessageId"),
        "origin.sender.platformId": author.get("platformId"),
        "topic": body.get("topic"),
        "origin.provider": origin.get("provider"),
        "origin.sender.displayName": author.get("displayName"),
        "mentions": body.get("mentions"),
    }
    groups: dict[str, dict[str, object]] = {"message_ids": {}, "ids": {}, "names": {}}
    for field, kind in MESSAGE_FIELDS.items():
        if kind != "mentions":
            groups[kind][field] = values[field]
    return message_limits.overlong_field(**groups, mentions=values["mentions"])


def check_outgoing(message: Any) -> None:
    """Refuse a caller's finished message, naming the caller's own field."""

    found = message_overflow(message)
    if found is not None:
        raise message_limits.refusal(found._replace(field=_CALLER_NAMES.get(found.field, found.field)))
