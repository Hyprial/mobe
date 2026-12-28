"""Internal C2 channel. Composition belongs inside the conversation module."""

from .channel import ConversationSyncChannel, PullResult
from .ports import DeviceAuthenticationRejected, DeviceSeal, SyncAdmission, SyncDocuments

__all__ = [
    "ConversationSyncChannel", "DeviceAuthenticationRejected", "DeviceSeal", "PullResult", "SyncAdmission",
    "SyncDocuments",
]
