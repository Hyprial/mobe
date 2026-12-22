"""Typed fake bases for edge.api application port tests."""

from __future__ import annotations

from .messaging.conversations import FakeConversationsPort, stub_conversations_port
from .messaging.message import FakeMessagePort, stub_message_port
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
    "FakeConversationsPort",
    "FakeIdentityPort",
    "FakeMaintenancePort",
    "FakeMessagePort",
    "FakeNetworkPort",
    "FakeRoutinePort",
    "FakeRoutineWorkflowPort",
    "FakeWorkflowPort",
    "stub_conversations_port",
    "stub_message_port",
]
