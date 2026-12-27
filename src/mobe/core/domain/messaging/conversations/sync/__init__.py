"""Internal C2 channel. Composition belongs inside the conversation module."""

from .channel import ConversationSyncChannel, PullResult
from .ports import DeviceSeal, SyncAdmission, SyncDocuments

__all__ = ["ConversationSyncChannel", "DeviceSeal", "PullResult", "SyncAdmission", "SyncDocuments"]
