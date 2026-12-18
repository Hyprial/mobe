"""Shared wire operations for daemon IPC hosts."""

from .ipc.subscription import METHOD as SUBSCRIPTION_METHOD
from .ipc.subscription import ipc_request_metadata, local_operator, peer_pid, serve_subscription

__all__ = ["SUBSCRIPTION_METHOD", "ipc_request_metadata", "local_operator", "peer_pid", "serve_subscription"]
