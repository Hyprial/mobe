"""Shared wire operations for daemon IPC hosts."""

from mobe.core.edge.api.ipc.subscription import METHOD as _STREAM_METHOD
from .ipc.page import (
    OPEN_METHOD, PAGE_VERSION, PageSession, PageSessions, hold_window, open_window, page_params,
    page_reply, page_request, run_page_call,
)
from .ipc.subscription import ipc_request_metadata, same_user_peer, serve_subscription
from .ports import (
    AdapterPort, AdapterRemoval, AgentDirectory, AgentPort, ConversationsPort,
    DaemonPort, DaemonProxyPort, DaemonProxyService, DaemonServiceReadinessPort, FeedPort,
    IdentityPort, MaintenancePort, MessagePort, MobilePort, ModelConfigurationPort, NetworkPort,
    NotificationsPort, OnboardingApplicationPort, OrgPort, PacControlPort, RequestFailureLogPort,
    RoutinePort, SecretCatalogPort, ServiceConnectPort,
    TeleportPort, UserAccountPort, WorkerRelayPort, WorkflowPort,
)
from .request_catalog.onboarding import (
    admitted_onboarding_context,
    current_onboarding_context,
)
from .request_catalog.registry import daemon_catalog, daemon_openapi
from .request_catalog.restore_light import catalog_readiness

SUBSCRIPTION_METHOD = _STREAM_METHOD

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
    "OPEN_METHOD",
    "OnboardingApplicationPort",
    "OrgPort",
    "PAGE_VERSION",
    "PacControlPort",
    "PageSession",
    "PageSessions",
    "RequestFailureLogPort",
    "RoutinePort",
    "SUBSCRIPTION_METHOD",
    "SecretCatalogPort",
    "ServiceConnectPort",
    "TeleportPort",
    "UserAccountPort",
    "WorkerRelayPort",
    "WorkflowPort",
    "admitted_onboarding_context",
    "catalog_readiness",
    "current_onboarding_context",
    "daemon_catalog",
    "daemon_openapi",
    "hold_window",
    "ipc_request_metadata",
    "open_window",
    "page_params",
    "page_reply",
    "page_request",
    "run_page_call",
    "same_user_peer",
    "serve_subscription",
]
