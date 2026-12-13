"""Sidecar-owned tailnet membership: explicit commands, never admission sets."""

from .impl import (
    AttachReceipt,
    attach,
)
from .wire import MembershipWireMixin

__all__ = [
    "AttachReceipt",
    "MembershipWireMixin",
    "attach",
]
