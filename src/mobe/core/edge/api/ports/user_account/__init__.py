"""Consumer-owned application port for the owner's user key and profile.

Opened in #1357 (#1414): the ``userKey.*`` and ``user.profile.*`` edge handlers
call these public members instead of the private producers that
``DaemonApplication`` inherits from ``_WiringServicesMixin``. The port only
carries requests to the application; signing policy, the key store and the
profile cell stay behind it, and no member returns key material.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class UserAccountPort(Protocol):
    """Typed application surface consumed by user key and owner profile handlers."""

    def preauthorize_user_key(
        self, method: str, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
    ) -> None: ...

    def dispatch_user_key(
        self, method: str, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
    ) -> Any: ...

    def owner_user_profile(self, params: Mapping[str, Any], origin: str | None) -> Any: ...


__all__ = ["UserAccountPort"]
