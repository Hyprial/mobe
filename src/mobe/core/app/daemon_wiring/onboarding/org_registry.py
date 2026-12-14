# Decision record (E1 composition seam for E2 default-org claim, 2026-12-14):
# - Provides an app-layer composition entry point for E2 login activation
#   without introducing any public RPC method or leaking registry credentials.
"""App-layer composition seam for E1 organization UUID claim."""

from __future__ import annotations

from typing import Any

from mobe.core.domain.cells.kinds.org.interface import DefaultOrgClaimOutcome
from mobe.core.domain.cells.kinds.org.network.request.operations import (
    claim_and_create_default_org,
)


def claim_and_create_default_org_for_app(
    app: Any,
    org: str,
    *,
    registry_claim: Any | None = None,
    timeout: float | None = None,
    verified_default_org_id: str | None = None,
) -> DefaultOrgClaimOutcome:
    """Run the off-turn default-organization UUID claim and ordinary root create for ``app``."""

    port = registry_claim
    if port is None:
        admission = getattr(app, "org_request_admission", None)
        if admission is not None and callable(getattr(admission, "org_registry_claim", None)):
            port = admission.org_registry_claim()
    return claim_and_create_default_org(
        app,
        org,
        registry_claim=port,
        timeout=timeout,
        verified_default_org_id=verified_default_org_id,
    )


__all__ = ["DefaultOrgClaimOutcome", "claim_and_create_default_org_for_app"]
