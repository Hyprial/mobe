"""Internal implementation package for forwarding membership operations."""

from .network import (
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

__all__ = [
    "AttachReceipt",
    "DetachReceipt",
    "MembershipTarget",
    "RevokeReceipt",
    "TargetKind",
    "attach",
    "detach",
    "resolve",
    "revoke",
]
