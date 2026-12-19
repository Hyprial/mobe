"""Shared wire operations for daemon IPC hosts."""

from mobe.core.edge.api.ipc.subscription import METHOD as _STREAM_METHOD
from .ipc.subscription import ipc_request_metadata, local_operator, peer_pid, serve_subscription
from .request_catalog.onboarding import (
    admitted_onboarding_context,
    current_onboarding_context,
)

SUBSCRIPTION_METHOD = _STREAM_METHOD

__all__ = [
    "SUBSCRIPTION_METHOD",
    "admitted_onboarding_context",
    "current_onboarding_context",
    "ipc_request_metadata",
    "local_operator",
    "peer_pid",
    "serve_subscription",
]
