"""Typed fake base class for edge.api NotificationsPort tests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class FakeNotificationsPort:
    """Notification port double whose unimplemented operation fails with its member name."""

    def dispatch_notification(self, method: str, params: Mapping[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("dispatch_notification")
