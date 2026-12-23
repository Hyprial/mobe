"""Application operations consumed by the conversation-backed feed handlers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class FeedPort(Protocol):
    def publish_feed_block(
        self, params: dict[str, Any], _trusted_message_origin: str | None = None
    ) -> dict[str, Any]: ...

    def dispatch_feed_request(
        self, method: str, params: Mapping[str, Any], _trusted_message_origin: str | None = None
    ) -> dict[str, Any]: ...


__all__ = ["FeedPort"]
