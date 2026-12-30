"""Consumer-owned application port for maintenance-domain operations.

Opened by ``config.get`` (#1452) and expanded in #1357 slice 8 (#1414) to
cover the maintenance and upgrade edge handlers (``autoupdate.status``,
``autoupdate.check``, ``autoupdate.trigger``, ``autoupdate.configure``, ``ps``,
``upgrade.steps.status``, ``upgrade.steps.run``) without reading
``DaemonApplication`` private members.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class MaintenancePort(Protocol):
    """Typed application surface consumed by maintenance-domain edge handlers."""

    @property
    def autoupdate_ready(self) -> bool: ...

    def config_get(self) -> dict[str, Any]: ...

    def autoupdate_status(self) -> Any: ...

    def autoupdate_check(self) -> Any: ...

    def autoupdate_trigger(self) -> Any: ...

    def autoupdate_configure(self, params: Mapping[str, Any]) -> Any: ...

    def ps(self, params: Mapping[str, Any]) -> Any: ...

    def upgrade_steps_status(self) -> dict[str, Any]: ...

    def upgrade_steps_run(self, *, membership_migration: Any) -> dict[str, Any]: ...


__all__ = ["MaintenancePort"]
