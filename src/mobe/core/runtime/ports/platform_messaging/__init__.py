"""Outbound platform messaging port and frozen value contracts (#2308 Steps 1-2)."""

from __future__ import annotations

import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol

AttachmentKind = Literal["file", "image"]
FailureState = Literal["not-sent", "unknown"]
ItemState = Literal["confirmed", "not-sent", "unknown", "unattempted"]
FailureKind = Literal["unsupported"]
FAILURE_KINDS: tuple[str, ...] = ("unsupported",)

_SENDER_DISPLAY_MAX_CHARS = 80


def display_sender(sender: str) -> str:
    """Render an attribution sender for a human-facing message line.

    ``sender`` arrives in an unauthenticated user-delivery frame, so it must
    not be able to fake message structure: control/format characters and
    line breaks are removed, whitespace collapsed and the length capped.  A
    well-formed identity is shown as is; anything that was changed or holds
    whitespace is quoted, so it cannot pass for the line around it.
    """

    cleaned = "".join(
        " " if unicodedata.category(char) in {"Zl", "Zp"} or char in "\r\n\t"
        else char
        for char in sender
        if unicodedata.category(char) not in {"Cc", "Cf", "Cs", "Co", "Cn"}
        or char in "\r\n\t"
    )
    cleaned = " ".join(cleaned.replace("「", "'").replace("」", "'").split())
    if len(cleaned) > _SENDER_DISPLAY_MAX_CHARS:
        cleaned = cleaned[: _SENDER_DISPLAY_MAX_CHARS - 1] + "…"
    if not cleaned:
        return "「未知发送方」"
    if cleaned != sender or " " in cleaned:
        return f"「{cleaned}」"
    return cleaned


@dataclass(frozen=True, slots=True)
class ChatTarget:
    native_id: str


@dataclass(frozen=True, slots=True)
class SendAttachment:
    name: str
    kind: AttachmentKind
    media_type: str
    data: bytes


@dataclass(frozen=True, slots=True)
class SendRequest:
    operation_id: str
    instance: str
    target: ChatTarget
    text: str | None = None
    sender: str | None = None
    attachments: tuple[SendAttachment, ...] = ()
    attribute: bool = True
    admitted: Callable[[], bool] | None = None

    @property
    def has_text(self) -> bool:
        return self.text is not None or (self.attribute and self.sender is not None)


@dataclass(frozen=True, slots=True)
class SendItemReceipt:
    kind: Literal["text", "file", "image"]
    index: int | None
    state: ItemState
    native_message_id: str | None = None
    reason: str | None = None
    file_name: str | None = None
    file_key: str | None = None
    image_key: str | None = None

    def to_payload(self, route: str, chat_id: str) -> dict[str, Any]:
        """One receipt row, under the chat's own route name so it can be resent on its own."""

        optional = (
            ("index", self.index), ("fileName", self.file_name),
            ("nativeMessageId", self.native_message_id),
            ("fileKey", self.file_key), ("imageKey", self.image_key),
            ("reason", self.reason),
        )
        return {
            "route": route, "chatId": chat_id, "kind": self.kind, "state": self.state,
            **{key: value for key, value in optional if value is not None},
        }


def items_with_state(
    attachments: tuple[SendAttachment, ...],
    state: ItemState,
    *,
    include_text: bool = False,
    start: int = 0,
    reason: str | None = None,
) -> tuple[SendItemReceipt, ...]:
    """Build item receipts in *state* for unreached or uncertain chat items."""

    prefix = (SendItemReceipt("text", None, state, reason=reason),) if include_text else ()
    return prefix + tuple(
        SendItemReceipt(att.kind, index, state, reason=reason, file_name=att.name)
        for index, att in enumerate(attachments[start:], start=start)
    )


@dataclass(frozen=True, slots=True)
class SendReceipt:
    native_message_id: str
    items: tuple[SendItemReceipt, ...]
    resource_deliveries: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class OperationFailure:
    state: FailureState
    cause: BaseException
    items: tuple[SendItemReceipt, ...]
    kind: FailureKind | None = None
    operation: str = "send"
    reason: str | None = None
    retryable: bool = False
    native_message_id: str | None = None
    resource_deliveries: tuple[dict[str, Any], ...] = ()

    def __post_init__(self) -> None:
        if self.state not in ("not-sent", "unknown"):
            raise ValueError(f"unsupported failure state: {self.state!r}")
        if self.kind is not None and self.kind not in FAILURE_KINDS:
            raise ValueError(f"unsupported failure kind: {self.kind!r}")
        if self.native_message_id is not None and not any(
            item.state == "confirmed" for item in self.items
        ):
            raise ValueError("OperationFailure with native_message_id requires a confirmed item")


class PlatformMessaging(Protocol):
    def send(self, request: SendRequest) -> SendReceipt | OperationFailure: ...


__all__ = [
    "AttachmentKind", "ChatTarget", "FAILURE_KINDS", "FailureKind", "FailureState",
    "ItemState", "OperationFailure", "PlatformMessaging", "SendAttachment",
    "SendItemReceipt", "SendReceipt", "SendRequest", "display_sender", "items_with_state",
]
