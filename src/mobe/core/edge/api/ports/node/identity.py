"""Consumer-owned application port for identity-domain operations.

Opened in #1357 slice 8 (#1414): the ``identity.whoami`` and
``user.device.*`` edge handlers call these public members instead of the
private producers that ``DaemonApplication`` inherits from
``_StatusViewsMixin`` and ``_WiringServicesMixin``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class IdentityPort(Protocol):
    """Typed application surface consumed by identity-domain edge handlers."""

    def identity_whoami(self, params: Mapping[str, Any]) -> Any: ...

    def admit_owner_device(self, params: Mapping[str, Any], origin: str | None) -> Any: ...

    def local_owner_device_state(self, params: Mapping[str, Any], *, refresh_after_write: bool) -> Any: ...

    def owner_device_pairing(self, action: str, params: Mapping[str, Any]) -> Any: ...

    def owner_device_receiver(self, action: str, params: Mapping[str, Any]) -> Any: ...


__all__ = ["IdentityPort"]
