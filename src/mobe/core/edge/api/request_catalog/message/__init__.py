"""Message request declarations shared by the registry and package exports."""

from .batch import PENDING_BATCH_BINDING, PENDING_BATCH_SPEC, pending_batch
from .query import (
    MESSAGE_QUERY_BINDING,
    MESSAGE_QUERY_SPEC,
    message_query,
)
from .status import MESSAGE_STATUS_BINDING, MESSAGE_STATUS_SPEC, message_status

__all__ = [
    "MESSAGE_STATUS_BINDING",
    "MESSAGE_QUERY_BINDING",
    "MESSAGE_QUERY_SPEC",
    "MESSAGE_STATUS_SPEC",
    "PENDING_BATCH_BINDING",
    "PENDING_BATCH_SPEC",
    "message_status",
    "message_query",
    "pending_batch",
]
