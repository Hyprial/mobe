"""Harness-neutral delivery value and prompt formatting."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping

from .origin import describe_sender


def _freeze_delivery_json(value: object) -> object:
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise TypeError("Harness delivery origin keys must be strings")
        return MappingProxyType(
            {key: _freeze_delivery_json(child) for key, child in value.items()}
        )
    if isinstance(value, list | tuple):
        return tuple(_freeze_delivery_json(child) for child in value)
    if value is None or isinstance(value, str | bool | int | float):
        return value
    raise TypeError(
        f"Harness delivery origin value is unsupported: {type(value).__name__}"
    )


@dataclass(frozen=True, slots=True)
class HarnessDelivery:
    """One daemon-owned inbox item handed to a managed streaming harness.

    Fields:
    - ``hook_text``: opaque text returned by a configured delivery hook. The
      daemon never parses or rewrites it; ``None`` preserves the historical
      prompt bytes.
    - ``hook_request``: internal recursion fence for the mechanism's own actor
      exchange.
    - ``notice``: ``True`` only when reconcile sourced this delivery from
      ``system_notices``.
    - ``batch_cursor``: the frozen snapshot cursor when ``message`` is a
      complete ``inbox-batch-v1`` rendering. Final model boundaries pass
      ``message`` verbatim in that case; the scalar prompt header is only for
      the retained single-message/mechanism path.
    - ``message_ids``: ordered members this batch delivery claims and settles
      independently.
    - ``workflow``: authoritative PAC classification, resolved before this
      delivery exists.
    """

    delivery_id: str
    conversation_id: str
    sender: str
    recipient: str
    message: str
    origin: Mapping[str, Any] | None = None
    hook_text: str | None = None
    hook_request: bool = False
    notice: bool = False
    batch_cursor: str | None = None
    message_ids: tuple[str, ...] = ()
    workflow: bool = False

    def __post_init__(self) -> None:
        if self.message_ids and self.delivery_id not in self.message_ids:
            raise ValueError("a batch delivery id must be one of its member message ids")
        if self.origin is not None:
            object.__setattr__(self, "origin", _freeze_delivery_json(self.origin))

    def model_prompt(self) -> str:
        """The exact model input for this delivery.

        A batch delivery already carries the daemon's complete
        ``inbox-batch-v1`` rendering, so the scalar header would wrap it a
        second time.  Everything else keeps the historical prompt, including
        mechanism hook text.
        """

        return self.message if self.batch_cursor is not None else delivery_prompt(self)


def delivery_prompt(delivery: HarnessDelivery) -> str:
    """The text a model receives for one delivery: a header, then the body.

    Headless workers used to receive the bare body, so they could not tell
    who wrote it or which of their identities it was addressed to.  The header
    uses the same bracketed shape as the pi interactive attach extension.
    """

    header = (
        f"[Harness Network message from {delivery.sender} to {delivery.recipient}"
    )
    chat_kind = (
        delivery.origin.get("chatKind")
        if isinstance(delivery.origin, Mapping)
        else None
    )
    if isinstance(chat_kind, str) and chat_kind:
        header += f" via {chat_kind} chat"
    provenance = (
        delivery.origin.get("via")
        if isinstance(delivery.origin, Mapping)
        else None
    )
    if isinstance(provenance, str) and provenance:
        header += f"; provenance: {provenance}"
    on_behalf_of = (
        delivery.origin.get("onBehalfOf")
        if isinstance(delivery.origin, Mapping)
        else None
    )
    if isinstance(on_behalf_of, str) and on_behalf_of:
        header += f"; on behalf of: {on_behalf_of}"
    human = describe_sender(delivery.origin, delivery.sender)
    if human is not None:
        header += f"; sender: {human}"
    prompt = f"{header}]\n{delivery.message}"
    if delivery.hook_text is None:
        return prompt
    return (
        f"{prompt}\n\n"
        "<<<MOBE-HOOK>>>\n"
        f"{delivery.hook_text}\n"
        "<<<END-MOBE-HOOK>>>"
    )


__all__ = [
    "HarnessDelivery",
    "delivery_prompt",
]
