"""Typed fake bases for edge.api application port tests."""

from __future__ import annotations

from .adapter import FakeAdapterPort, FakeAdapterRemoval
from .identity import FakeIdentityPort
from .maintenance import FakeMaintenancePort
from .network import FakeNetworkPort
from .routine import FakeRoutinePort
from .workflow import FakeWorkflowPort


class FakeRoutineWorkflowPort(FakeRoutinePort, FakeWorkflowPort):
    """Combined typed fake base for handlers needing RoutinePort and WorkflowPort."""


__all__ = [
    "FakeAdapterPort",
    "FakeAdapterRemoval",
    "FakeIdentityPort",
    "FakeMaintenancePort",
    "FakeNetworkPort",
    "FakeRoutinePort",
    "FakeRoutineWorkflowPort",
    "FakeWorkflowPort",
]
