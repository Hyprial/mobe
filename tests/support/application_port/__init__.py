"""Typed fake bases for edge.api application port tests."""

from __future__ import annotations

from .routine import FakeRoutinePort
from .workflow import FakeWorkflowPort


class FakeRoutineWorkflowPort(FakeRoutinePort, FakeWorkflowPort):
    """Combined typed fake base for handlers needing RoutinePort and WorkflowPort."""


__all__ = [
    "FakeRoutinePort",
    "FakeRoutineWorkflowPort",
    "FakeWorkflowPort",
]
