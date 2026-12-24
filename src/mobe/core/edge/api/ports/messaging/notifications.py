"""Consumer-owned application port for the local operator's notifications.

Opened in #1357 (#1414): the ``notifications.*`` edge handlers call this public
member instead of the private producer inherited by ``DaemonApplication``.
Notification persistence and owner scoping stay behind the application port.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class NotificationsPort(Protocol):
    """Typed application surface consumed by owner notification handlers."""

    def dispatch_notification(self, method: str, params: Mapping[str, Any]) -> dict[str, Any]: ...


__all__ = ["NotificationsPort"]
