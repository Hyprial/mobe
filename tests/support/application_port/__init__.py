"""Typed fake bases for edge.api application port tests."""

from __future__ import annotations

from .node.adapter import FakeAdapterPort, FakeAdapterRemoval
from .node.agent import FakeAgentPort
from .node.identity import FakeIdentityPort
from .node.maintenance import FakeMaintenancePort
from .node.network import FakeNetworkPort
from .pac.routine import FakeRoutinePort
from .pac.workflow import FakeWorkflowPort


class FakeRoutineWorkflowPort(FakeRoutinePort, FakeWorkflowPort):
    """Combined typed fake base for handlers needing RoutinePort and WorkflowPort."""


__all__ = [
    "FakeAdapterPort",
    "FakeAdapterRemoval",
    "FakeAgentPort",
    "FakeIdentityPort",
    "FakeMaintenancePort",
    "FakeNetworkPort",
    "FakeRoutinePort",
    "FakeRoutineWorkflowPort",
    "FakeWorkflowPort",
]
