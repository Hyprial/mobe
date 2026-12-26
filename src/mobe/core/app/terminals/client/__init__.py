"""Local hc JSON-RPC client interfaces."""

from .events import HcEventSubscription
from .protocol import (
    CoreIdentity,
    CoreStatus,
    HcDeliveryUnknownError,
    HcHeartbeatTimeout,
    HcRpcError,
    HcStreamClosed,
    HcStreamEvent,
    HcTransportError,
    HelloResult,
    HolderInfo,
    SubscribeSnapshot,
    TerminalRecord,
    TerminalSendResult,
    TerminalStatus,
)
from .rpc import HcClient, probe_socket_alive

__all__ = [
    "CoreIdentity",
    "CoreStatus",
    "HcClient",
    "HcDeliveryUnknownError",
    "HcEventSubscription",
    "HcHeartbeatTimeout",
    "HcRpcError",
    "HcStreamClosed",
    "HcStreamEvent",
    "HcTransportError",
    "HelloResult",
    "HolderInfo",
    "SubscribeSnapshot",
    "TerminalRecord",
    "TerminalSendResult",
    "TerminalStatus",
    "probe_socket_alive",
]
