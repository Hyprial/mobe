"""Producer-shaped inputs, results and recording bindings for B3."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from typing import Any

from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage
from mobe.kernel import ipc_errors
from tests.daemon.application.transport.channel.support import pending_message

MESSAGE_METHODS = (
    "message.pending.list",
    "message.pending.wait",
    "message.read_body",
    "message.settle_hint",
    "message.ack",
    "message.reply",
)
CONSUMER_METHODS = (*MESSAGE_METHODS, "outbox.prune")
MUTATING_METHODS = frozenset(
    {
        "message.pending.list",
        "message.read_body",
        "message.ack",
        "message.reply",
        "outbox.prune",
    }
)
CONSUMER_READ_METHODS = frozenset(
    {
        "message.pending.list",
        "message.pending.wait",
        "message.read_body",
        "message.settle_hint",
        "message.ack",
    }
)
WORKER_RELAY_METHODS = frozenset(
    {
        "message.pending.list",
        "message.read_body",
        "message.settle_hint",
        "message.ack",
        "message.reply",
    }
)
COMMON_MESSAGE_ERRORS = frozenset(
    {
        ipc_errors.INVALID_ARGUMENT,
        ipc_errors.CALLER_NOT_AUTHORIZED,
        ipc_errors.SENDER_NOT_AUTHENTICATED,
        ipc_errors.SENDER_UNRESOLVED,
        ipc_errors.AMBIGUOUS_TARGET,
        ipc_errors.AGENT_ADDRESS_RETIRED,
        ipc_errors.INVALID_AGENT_NAME,
        ipc_errors.STALE_SESSION,
        ipc_errors.SESSION_SUPERSEDED,
        ipc_errors.INVALID_SESSION_SOURCE,
    }
)
HANDLERS = {
    "message.pending.list": "_ipc_message_pending_list",
    "message.pending.wait": "_ipc_message_pending_wait",
    "message.read_body": "_ipc_message_read_body",
    "message.settle_hint": "_ipc_message_settle_hint",
    "message.ack": "_ipc_message_ack",
    "message.reply": "_ipc_message_reply",
    "outbox.prune": "_ipc_outbox_prune",
}
PARAM_FIELDS = {
    "message.pending.list": {"actor", "from", "sessionRef", "onBehalfOf", "fetched"},
    "message.pending.wait": {
        "actor",
        "from",
        "sessionRef",
        "onBehalfOf",
        "knownMessageIds",
        "holdMs",
    },
    "message.read_body": {"actor", "from", "sessionRef", "onBehalfOf", "messageId"},
    "message.settle_hint": {"actor", "from", "sessionRef", "onBehalfOf", "messageId"},
    "message.ack": {"actor", "from", "sessionRef", "onBehalfOf", "messageId"},
    "message.reply": {
        "actor",
        "from",
        "sessionRef",
        "onBehalfOf",
        "messageId",
        "summary",
        "message",
        "mentions",
        "noMention",
        "resourcePaths",
    },
    "outbox.prune": {"dryRun"},
}


def params_for(method: str) -> dict[str, Any]:
    common: dict[str, Any] = {"actor": "alice", "sessionRef": "session-1"}
    values: dict[str, Any] = {
        "message.pending.list": {**common, "fetched": True},
        "message.pending.wait": {
            **common,
            "knownMessageIds": ["message-1"],
            "holdMs": 0,
        },
        "message.read_body": {**common, "messageId": "message-1"},
        "message.settle_hint": {**common, "messageId": "message-1"},
        "message.ack": {**common, "messageId": "message-1"},
        "message.reply": {
            **common,
            "messageId": "message-1",
            "summary": "reply summary",
            "message": "reply body",
            "mentions": [],
            "noMention": False,
            "resourcePaths": [],
        },
        "outbox.prune": {"dryRun": True},
    }
    return deepcopy(values[method])


def reply_params(**changes: Any) -> dict[str, Any]:
    params = params_for("message.reply")
    for optional in ("mentions", "noMention", "resourcePaths"):
        del params[optional]
    params.update(changes)
    return params


def _origin() -> dict[str, Any]:
    return {
        "via": "adapter",
        "chatKind": "dm",
        "provider": "lark",
        "producerExtension": {"future": [None, True, 3, "value"]},
    }


def pending_result() -> dict[str, Any]:
    row = {
        "messageId": "message-1",
        "deliveryId": "message-1",
        "conversationId": "conversation-1",
        "from": "agent:op:node-2:bob",
        "to": "agent:op:node-1:alice",
        "intent": "request",
        "kind": "message",
        "summary": "summary",
        "bodyBytes": 12,
        "origin": _origin(),
    }
    notice = {
        **row,
        "messageId": "notice-1",
        "deliveryId": "notice-1",
        "from": "system:mobe:node-1",
        "intent": "system",
        "kind": "notice",
        "summary": "system notice",
        "bodyBytes": 0,
    }
    return {"ok": True, "messages": [notice, row], "daemonEpoch": "epoch-1"}


def result_for(method: str) -> dict[str, Any]:
    values = {
        "message.pending.list": pending_result(),
        "message.pending.wait": {
            "ok": True,
            "changed": False,
            "held": True,
            "daemonEpoch": "epoch-1",
        },
        "message.read_body": {
            "ok": True,
            "messageId": "message-1",
            "conversationId": "conversation-1",
            "from": "agent:op:node-2:bob",
            "to": "agent:op:node-1:alice",
            "intent": "request",
            "summary": "summary",
            "message": "durable body",
            "bodyBytes": 12,
            "origin": _origin(),
            "pending": True,
            "fetched": True,
        },
        "message.settle_hint": {
            "ok": True,
            "messageId": "message-1",
            "hint": "keep",
            "pending": True,
        },
        "message.ack": {
            "ok": True,
            "messageId": "message-1",
            "acknowledged": True,
        },
        "message.reply": {
            "ok": True,
            "messageId": "message-1",
            "replyMessageId": "reply-1",
            "replied": True,
            "acknowledged": True,
            "queued": False,
        },
        "outbox.prune": {
            "ok": True,
            "dryRun": True,
            "pruned": [
                {
                    "messageId": "message-1",
                    "recipient": "channel:legacy",
                    "reason": "UNDELIVERABLE_SCHEME",
                    "createdAtMs": 1,
                    "attempts": 2,
                }
            ],
            "prunedCount": 1,
            "remainingCount": 3,
        },
    }
    return deepcopy(values[method])


def reply_results() -> tuple[dict[str, Any], ...]:
    base = {
        "messageId": "message-1",
        "replyMessageId": "reply-1",
    }
    return (
        result_for("message.reply"),
        {**base, "ok": True, "replied": True, "acknowledged": True, "queued": True},
        {
            **base,
            "ok": False,
            "replied": False,
            "acknowledged": False,
            "queued": True,
            "code": "REPLY_SETTLEMENT_PENDING",
            "retryable": True,
            "hint": "retry joins the same receipt",
        },
        {
            **base,
            "ok": False,
            "replied": False,
            "acknowledged": False,
            "queued": True,
            "code": "REPLY_ALREADY_SUBMITTED",
            "retryable": False,
            "settled": False,
        },
        {
            **base,
            "ok": False,
            "replied": True,
            "acknowledged": True,
            "queued": False,
            "code": "REPLY_ALREADY_SUBMITTED",
            "retryable": False,
            "settled": True,
        },
        {
            **base,
            "ok": False,
            "replied": False,
            "acknowledged": False,
            "queued": True,
            "code": "REPLY_ALREADY_SUBMITTED",
            "retryable": False,
        },
        {
            **base,
            "ok": False,
            "replied": False,
            "acknowledged": False,
            "queued": False,
            "code": "REPLY_DELIVERY_PENDING",
        },
        {
            **base,
            "ok": False,
            "replied": False,
            "acknowledged": False,
            "queued": False,
            "code": "DELIVERY_RETRY_EXHAUSTED",
        },
        {
            **base,
            "ok": False,
            "replied": False,
            "acknowledged": False,
            "queued": False,
            "code": "TTL_EXPIRED",
        },
        {
            **base,
            "ok": False,
            "replied": False,
            "acknowledged": False,
            "queued": False,
            "code": "TARGET_UNRESOLVED",
        },
        {
            **base,
            "ok": False,
            "replied": True,
            "acknowledged": False,
            "queued": False,
            "code": "MESSAGE_ACK_UNAVAILABLE",
        },
    )


class ProxyApp:
    def __init__(
        self,
        *,
        result: Any = None,
        error: BaseException | None = None,
    ) -> None:
        self.result = result
        self.error = error
        self.calls: list[tuple[str, dict[str, Any], str | None]] = []

    def _answer(self, method: str, params: dict[str, Any], origin: str | None) -> Any:
        self.calls.append((method, params, origin))
        if self.error is not None:
            raise self.error
        result = result_for(method) if self.result is None else self.result
        if callable(result):
            result = result(method, params)
        return deepcopy(result)

    def _ipc_message_pending_list(self, method, params, _trusted_message_origin=None):
        return self._answer(method, params, _trusted_message_origin)

    def _ipc_message_pending_wait(self, method, params, _trusted_message_origin=None):
        return self._answer(method, params, _trusted_message_origin)

    def _ipc_message_read_body(self, method, params, _trusted_message_origin=None):
        return self._answer(method, params, _trusted_message_origin)

    def _ipc_message_settle_hint(self, method, params, _trusted_message_origin=None):
        return self._answer(method, params, _trusted_message_origin)

    def _ipc_message_ack(self, method, params, _trusted_message_origin=None):
        return self._answer(method, params, _trusted_message_origin)

    def _ipc_message_reply(self, method, params, _trusted_message_origin=None):
        return self._answer(method, params, _trusted_message_origin)

    def _ipc_outbox_prune(self, params):
        return self._answer("outbox.prune", params, None)


def message(
    message_id: str = "message-1",
    *,
    sender: str = "agent:op:node-2:bob",
    recipient: str = "agent:op:node-1:alice",
    conversation_id: str = "conversation-1",
    body: str = "durable body",
    intent: str = "request",
    created_at_ms: int = 1,
) -> InboxMessage:
    return replace(
        pending_message(),
        message_id=message_id,
        sender=sender,
        recipient=recipient,
        conversation_id=conversation_id,
        payload=(f'{{"message":"{body}"}}').encode(),
        intent=intent,
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=created_at_ms,
        summary="summary",
    )


__all__ = [
    "COMMON_MESSAGE_ERRORS",
    "CONSUMER_METHODS",
    "CONSUMER_READ_METHODS",
    "HANDLERS",
    "MESSAGE_METHODS",
    "MUTATING_METHODS",
    "PARAM_FIELDS",
    "ProxyApp",
    "WORKER_RELAY_METHODS",
    "message",
    "params_for",
    "pending_result",
    "reply_params",
    "reply_results",
    "result_for",
]
