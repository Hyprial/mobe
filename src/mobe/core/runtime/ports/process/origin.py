"""Harness-neutral message origin normalization and sender projection.

Decision (Allen, 2026-11-19, 「同意，来源信息里有不认识的字段时，把那些字段丢掉」):
a message's ``origin`` is published in one closed shape, and reads are robust
against whatever is stored.  ``published_origin`` keeps only the fields that
shape declares, each with a usable value, and drops everything else; a sender
block without a platform account is dropped whole.  Storage is never
rewritten: only the published view is normalised, so one stored row can never
fail a read that publishes several.  Writes apply the same sender and chat-kind
rules (``origin_sender``, ``ORIGIN_CHAT_KINDS``) to what an adapter reports.
"""

from __future__ import annotations

from typing import Any, Mapping

from mobe.kernel import ADAPTER_URI_PREFIX


ORIGIN_CHAT_KINDS = frozenset({"dm", "group"})
ORIGIN_SENDER_FIELDS = ("kind", "platformId", "displayName")
ORIGIN_FIELD_MAX_CHARS = 256
_ORIGIN_TEXT_FIELDS = frozenset(
    {"via", "provider", "platformMessageId", "platformCreatedAt", "onBehalfOf", "mechanism"}
)


def origin_sender(value: object) -> dict[str, Any] | None:
    """The closed sender block, or ``None`` when it names no platform account."""

    if not isinstance(value, Mapping):
        return None
    sender: dict[str, Any] = {}
    for field in ORIGIN_SENDER_FIELDS:
        text = value.get(field)
        sender[field] = (
            text[:ORIGIN_FIELD_MAX_CHARS] if isinstance(text, str) and text else None
        )
    return sender if sender["platformId"] is not None else None


def published_origin(origin: object) -> dict[str, Any]:
    """The declared fields of a stored origin, in stored order; nothing else."""

    if not isinstance(origin, Mapping):
        return {}
    published: dict[str, Any] = {}
    for key, value in origin.items():
        if key == "sender":
            sender = origin_sender(value)
            if sender is not None:
                published[key] = sender
        elif key == "chatKind":
            if isinstance(value, str) and value in ORIGIN_CHAT_KINDS:
                published[key] = value
        elif key in _ORIGIN_TEXT_FIELDS and isinstance(value, str) and value:
            published[key] = value
    return published


def published_message_origin(body: object, sender: str) -> dict[str, Any]:
    """The stored origin in the published shape, never failing on its content."""

    stored = body.get("origin") if isinstance(body, dict) else None
    published = published_origin(stored)
    if published:
        return published
    return visible_message_origin({}, sender)


def visible_message_origin(body: object, sender: str) -> dict[str, Any]:
    """Project stored provenance without granting trust to a missing record."""

    origin = body.get("origin") if isinstance(body, dict) else None
    if isinstance(origin, dict) and origin:
        return origin
    if sender.startswith(ADAPTER_URI_PREFIX):
        via = "adapter"
    elif sender.startswith("user:"):
        via = "operator"
    else:
        via = "daemon"
    return {"via": via}


def describe_sender(origin: Mapping[str, Any] | None, via: str) -> str | None:
    """One line naming the platform account behind an adapter-relayed message.

    ``via`` is the adapter address the message came from (its ``from``),
    printed verbatim.  The line is the same for every adapter kind and makes
    no claim about who the person is: an IM sender is whoever owns the
    account, and a display name is only what the adapter observed.
    """

    sender = origin.get("sender") if isinstance(origin, Mapping) else None
    if not isinstance(sender, Mapping):
        return None
    account = sender.get("platformId")
    if not isinstance(account, str) or not account:
        return None
    name = sender.get("displayName")
    shown = name if isinstance(name, str) and name else account
    return f"{shown} (via {via}, account {account})"


__all__ = [
    "ORIGIN_CHAT_KINDS",
    "ORIGIN_FIELD_MAX_CHARS",
    "ORIGIN_SENDER_FIELDS",
    "describe_sender",
    "origin_sender",
    "published_message_origin",
    "published_origin",
    "visible_message_origin",
]
