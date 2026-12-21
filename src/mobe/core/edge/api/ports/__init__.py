"""Consumer-owned typed application ports for edge.api."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .adapter import AdapterPort, AdapterRemoval
from .identity import IdentityPort
from .maintenance import MaintenancePort
from .network import NetworkPort
from .routine import RoutinePort
from .workflow import WorkflowPort


@runtime_checkable
class RoutineWorkflowPort(RoutinePort, WorkflowPort, Protocol):
    """Combined port for edge handlers that need routine and workflow caller methods."""


__all__ = [
    "AdapterPort",
    "AdapterRemoval",
    "IdentityPort",
    "MaintenancePort",
    "NetworkPort",
    "RoutinePort",
    "RoutineWorkflowPort",
    "WorkflowPort",
]
