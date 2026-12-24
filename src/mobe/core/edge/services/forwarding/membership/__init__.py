"""Sidecar-owned tailnet membership: explicit commands, never admission sets."""

from .impl import (
    AttachReceipt,
    attach,
)
from .wire import MembershipWireMixin, RosterRead

__all__ = [
    "AttachReceipt",
    "MembershipWireMixin",
    "RosterRead",
    "attach",
]
