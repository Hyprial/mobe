"""Consumer-owned application port for maintenance-domain operations.

Opened by ``config.get`` (#1452): the handler reads every operator setting
through ``config_get`` instead of reaching ``app._autoupdate`` or an app
module.  Later maintenance handlers add their methods here.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class MaintenancePort(Protocol):
    """Typed application surface consumed by maintenance-domain edge handlers."""

    def config_get(self) -> dict[str, Any]: ...


__all__ = ["MaintenancePort"]
