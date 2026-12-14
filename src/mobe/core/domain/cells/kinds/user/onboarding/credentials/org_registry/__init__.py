"""Credential-layer BetterAuth organization registry claim adapter."""

from __future__ import annotations

from .service import OrgRegistryClaimService
from .wire import (
    BETTERAUTH_ORG_REGISTRY_BASE_PATH,
    BetterAuthOrgRegistryWireContract,
)

__all__ = [
    "BETTERAUTH_ORG_REGISTRY_BASE_PATH",
    "BetterAuthOrgRegistryWireContract",
    "OrgRegistryClaimService",
]
