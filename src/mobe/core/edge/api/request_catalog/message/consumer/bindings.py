"""Delegate consumer declarations to their existing application handlers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ....ports import MessagePort
from .specs import (
    ACK_SPEC,
    OUTBOX_PRUNE_SPEC,
    PENDING_LIST_SPEC,
    PENDING_WAIT_SPEC,
    READ_BODY_SPEC,
    REPLY_SPEC,
    SETTLE_HINT_SPEC,
)


def pending_list(
    app: MessagePort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app.list_pending_messages(
        "message.pending.list",
        dict(params),
        _trusted_message_origin=trusted_message_origin,
    )


def pending_wait(
    app: MessagePort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app.wait_pending_messages(
        "message.pending.wait",
        dict(params),
        _trusted_message_origin=trusted_message_origin,
    )


def read_body(
    app: MessagePort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app.read_message_body(
        "message.read_body",
        dict(params),
        _trusted_message_origin=trusted_message_origin,
    )


def settle_hint(
    app: MessagePort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app.record_settle_hint(
        "message.settle_hint",
        dict(params),
        _trusted_message_origin=trusted_message_origin,
    )


def ack(
    app: MessagePort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app.acknowledge_message(
        "message.ack",
        dict(params),
        _trusted_message_origin=trusted_message_origin,
    )


def reply(
    app: MessagePort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app.submit_message_reply(
        "message.reply",
        dict(params),
        _trusted_message_origin=trusted_message_origin,
    )


def outbox_prune(
    app: MessagePort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    del trusted_message_origin
    return app.prune_outbox_entries(dict(params))


BINDINGS = (
    (PENDING_LIST_SPEC, pending_list),
    (PENDING_WAIT_SPEC, pending_wait),
    (READ_BODY_SPEC, read_body),
    (SETTLE_HINT_SPEC, settle_hint),
    (ACK_SPEC, ack),
    (REPLY_SPEC, reply),
    (OUTBOX_PRUNE_SPEC, outbox_prune),
)
