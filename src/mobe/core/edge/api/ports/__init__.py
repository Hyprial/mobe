"""Consumer-owned typed application ports for edge.api."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .messaging.message import MessagePort
from .node.adapter import AdapterPort, AdapterRemoval
from .node.agent import AgentDirectory, AgentPort
from .node.identity import IdentityPort
from .node.maintenance import MaintenancePort
from .node.network import NetworkPort
from .pac.routine import RoutinePort
from .pac.workflow import WorkflowPort


@runtime_checkable
class RoutineWorkflowPort(RoutinePort, WorkflowPort, Protocol):
    """Combined port for edge handlers that need routine and workflow caller methods."""


__all__ = [
    "AdapterPort",
    "AdapterRemoval",
    "AgentDirectory",
    "AgentPort",
    "IdentityPort",
    "MaintenancePort",
    "MessagePort",
    "NetworkPort",
    "RoutinePort",
    "RoutineWorkflowPort",
    "WorkflowPort",
]
