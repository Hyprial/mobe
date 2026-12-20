"""Typed fake base class for edge.api MaintenancePort tests."""

from __future__ import annotations

from typing import Any


class FakeMaintenancePort:
    """Typed test double base implementing MaintenancePort with NotImplementedError defaults."""

    def config_get(self) -> dict[str, Any]:
        raise NotImplementedError("config_get")
