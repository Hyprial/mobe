"""Credential-boundary org-request mailbox package."""

from __future__ import annotations

from .service import OrgRequestMailboxService
from .wire import BetterAuthMailboxWireContract, UnconfiguredMailboxWireContract

__all__ = [
    "BetterAuthMailboxWireContract",
    "OrgRequestMailboxService",
    "UnconfiguredMailboxWireContract",
]
