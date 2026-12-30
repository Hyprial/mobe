"""Typed fake base class for edge.api MaintenancePort tests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class FakeMaintenancePort:
    """Typed test double base implementing MaintenancePort with NotImplementedError defaults."""

    @property
    def autoupdate_ready(self) -> bool:
        raise NotImplementedError("autoupdate_ready")

    def config_get(self) -> dict[str, Any]:
        raise NotImplementedError("config_get")

    def autoupdate_status(self) -> Any:
        raise NotImplementedError("autoupdate_status")

    def autoupdate_check(self) -> Any:
        raise NotImplementedError("autoupdate_check")

    def autoupdate_trigger(self) -> Any:
        raise NotImplementedError("autoupdate_trigger")

    def autoupdate_configure(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("autoupdate_configure")

    def ps(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("ps")

    def upgrade_steps_status(self) -> dict[str, Any]:
        raise NotImplementedError("upgrade_steps_status")

    def upgrade_steps_run(self, *, membership_migration: Any) -> dict[str, Any]:
        raise NotImplementedError("upgrade_steps_run")


__all__ = ["FakeMaintenancePort"]
