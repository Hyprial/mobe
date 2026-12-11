"""Sidecar-owned tailnet membership: explicit commands, never admission sets."""

from .impl import (
    AttachReceipt,
    DetachReceipt,
    MembershipTarget,
    RevokeReceipt,
    TargetKind,
    attach,
    detach,
    resolve,
    revoke,
)
from .removal import RemovalJournal
from .wire import MembershipWireMixin

__all__ = [
    "AttachReceipt",
    "DetachReceipt",
    "MembershipTarget",
    "MembershipWireMixin",
    "RemovalJournal",
    "RevokeReceipt",
    "TargetKind",
    "attach",
    "detach",
    "resolve",
    "revoke",
]
