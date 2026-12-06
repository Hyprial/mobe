"""Read local Org grant evidence using the serving daemon's own identity."""

from __future__ import annotations

from typing import TYPE_CHECKING

from mobe.core.app.configuration.identity import bound_user_uid
from mobe.core.domain.cells.kinds.org.interface import (
    OrgGrantEvidence,
    lookup_owner_org_cell,
    read_org_grant_evidence,
)
from mobe.kernel import canonical_user_uri

if TYPE_CHECKING:
    from mobe.core.app.application import DaemonApplication


def read_local_owner_org_grant_evidence(
    app: DaemonApplication, *, org: str, grant_id: str | None = None,
) -> OrgGrantEvidence:
    """Observe only a loaded local owner Org Cell; this is not grant authorization.

    The caller supplies a target, not an identity. Neither a join receipt nor
    a username-only seat proves an ordinary member's writer binding.
    """

    owner, issuer = app.owner, app.user_issuer
    uid = bound_user_uid(app.mobe_home, owner, app.user_id, issuer)
    if uid is None:
        return OrgGrantEvidence("unverified-writer")
    runtime = app._orgfs_runtime
    if runtime is None:
        return OrgGrantEvidence("unavailable")
    cell = lookup_owner_org_cell(app, org=org)
    return read_org_grant_evidence(
        runtime.facade, org=org, org_cell=cell, issuer=issuer, uid=uid,
        writer=canonical_user_uri(owner), grant_id=grant_id,
    )


__all__ = ["read_local_owner_org_grant_evidence"]
