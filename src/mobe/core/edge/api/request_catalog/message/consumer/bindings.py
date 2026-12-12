"""Delegate consumer declarations to their existing application handlers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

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
    app: Any,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app._ipc_message_pending_list(
        "message.pending.list",
        dict(params),
        _trusted_message_origin=trusted_message_origin,
    )


def pending_wait(
    app: Any,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app._ipc_message_pending_wait(
        "message.pending.wait",
        dict(params),
        _trusted_message_origin=trusted_message_origin,
    )


def read_body(
    app: Any,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app._ipc_message_read_body(
        "message.read_body",
        dict(params),
        _trusted_message_origin=trusted_message_origin,
    )


def settle_hint(
    app: Any,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app._ipc_message_settle_hint(
        "message.settle_hint",
        dict(params),
        _trusted_message_origin=trusted_message_origin,
    )


def ack(
    app: Any,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app._ipc_message_ack(
        "message.ack",
        dict(params),
        _trusted_message_origin=trusted_message_origin,
    )


def reply(
    app: Any,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app._ipc_message_reply(
        "message.reply",
        dict(params),
        _trusted_message_origin=trusted_message_origin,
    )


def outbox_prune(
    app: Any,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    del trusted_message_origin
    return app._ipc_outbox_prune(dict(params))


BINDINGS = (
    (PENDING_LIST_SPEC, pending_list),
    (PENDING_WAIT_SPEC, pending_wait),
    (READ_BODY_SPEC, read_body),
    (SETTLE_HINT_SPEC, settle_hint),
    (ACK_SPEC, ack),
    (REPLY_SPEC, reply),
    (OUTBOX_PRUNE_SPEC, outbox_prune),
)
