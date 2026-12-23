"""Consumer-owned typed application ports for edge.api."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .daemon import (
    DaemonPort,
    DaemonProxyPort,
    DaemonProxyService,
    DaemonServiceReadinessPort,
    OnboardingApplicationPort,
    RequestFailureLogPort,
)
from .messaging.conversations import ConversationsPort
from .messaging.feed import FeedPort
from .messaging.message import MessagePort
from .messaging.notifications import NotificationsPort
from .messaging.worker_relay import WorkerRelayPort
from .model import ModelConfigurationPort, SecretCatalogPort
from .node.adapter import AdapterPort, AdapterRemoval
from .node.agent import AgentDirectory, AgentPort, TeleportPort
from .node.identity import IdentityPort
from .node.maintenance import MaintenancePort
from .node.mobile import MobilePort
from .node.network import NetworkPort
from .organization import OrgPort, OrgRequestService
from .pac.control import PacControlPort
from .pac.routine import RoutinePort
from .pac.workflow import WorkflowPort
from .service_connect import ServiceConnectPort
from .user_account import UserAccountPort


@runtime_checkable
class RoutineWorkflowPort(RoutinePort, WorkflowPort, Protocol):
    """Combined port for edge handlers that need routine and workflow caller methods."""


__all__ = [
    "AdapterPort",
    "AdapterRemoval",
    "AgentDirectory",
    "AgentPort",
    "ConversationsPort",
    "DaemonPort",
    "DaemonProxyPort",
    "DaemonProxyService",
    "DaemonServiceReadinessPort",
    "FeedPort",
    "IdentityPort",
    "MaintenancePort",
    "MessagePort",
    "MobilePort",
    "ModelConfigurationPort",
    "NetworkPort",
    "NotificationsPort",
    "OnboardingApplicationPort",
    "OrgPort",
    "OrgRequestService",
    "PacControlPort",
    "RequestFailureLogPort",
    "RoutinePort",
    "RoutineWorkflowPort",
    "SecretCatalogPort",
    "ServiceConnectPort",
    "TeleportPort",
    "UserAccountPort",
    "WorkerRelayPort",
    "WorkflowPort",
]
