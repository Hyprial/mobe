"""Typed fake base for FeedPort dispatch tests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class FakeFeedPort:
    def publish_feed_block(
        self, params: dict[str, Any], _trusted_message_origin: str | None = None
    ) -> dict[str, Any]:
        raise NotImplementedError("publish_feed_block")

    def dispatch_feed_request(
        self, method: str, params: Mapping[str, Any], _trusted_message_origin: str | None = None
    ) -> dict[str, Any]:
        raise NotImplementedError("dispatch_feed_request")
