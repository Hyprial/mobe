"""Sidecar-owned tailnet membership: explicit commands, never admission sets."""

from .hardening.rows import offline_rows
from .hardening.spaces import space_skip_reason
from .impl import (
    AttachReceipt,
    attach,
)
from .wire import MembershipWireMixin

__all__ = [
    "AttachReceipt",
    "MembershipWireMixin",
    "offline_rows",
    "space_skip_reason",
    "attach",
]
