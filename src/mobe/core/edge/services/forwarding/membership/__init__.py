"""Sidecar-owned tailnet membership: explicit commands, never admission sets."""

from .hardening.rows import offline_rows
from .hardening.spaces import space_skip_reason
from .impl import (
    AttachReceipt,
    DetachReceipt,
    RevokeReceipt,
    attach,
    detach,
    revoke,
)
from .removal import RemovalJournal
from .wire import MembershipWireMixin

__all__ = [
    "AttachReceipt",
    "DetachReceipt",
    "MembershipWireMixin",
    "RemovalJournal",
    "RevokeReceipt",
    "offline_rows",
    "space_skip_reason",
    "attach",
    "detach",
    "revoke",
]
