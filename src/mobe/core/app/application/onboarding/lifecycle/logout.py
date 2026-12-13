"""The logout artifact port and the secret-free logout receipt projections.

Decision: identity-http-a5-logout-custody-20261106 (split out for the 1000-line
module budget; behaviour is unchanged).
Decision: daemon-owned logout, 2026-11-09 (intg/gui-setting-fix-109): the A5
supervisor registration above is superseded on the daemon side — the serving
gateway completes a logout itself and never consults a capability again.  This
module keeps the receipt projections; the shell supervisor seam
(``operations.custody``) and its coordinator were deleted in Z-7 A2.
Decision: L1 (owner 2026-11-21): the unreferenced stop-proof and custody
vocabulary (``LogoutStopUnproven``, ``LogoutStopProof``,
``LogoutCustodyCapability``) is deleted with ``DAEMON_STOP_UNPROVEN``.

The projections below stay read-only: no journal write, no credential read and
no invented failure detail.

Decision: logout revocation (plan ``step3-logout-revocation-plan.md``; t1rd and
t257 rulings 2026-12-08).  Both logout paths call ``logout_issuer_revocation``
between the durable ``attempted`` mark and the removal; it only calls the
identity service's ``revoke_refresh_token`` and never reads a credential.  The
issuer is ``settings.identityIssuer`` (empty: ``skipped``, the service is not
called) and the client id comes from the login profile resolver, so a token is
revoked as the client it was issued to.  Best effort: nothing it does can fail
a logout.  A factory or resolver failure, or an identity port without
``revoke_refresh_token``, sends nothing (``skipped``); a
service call that raises may have sent the request (``unreachable``).  The
receipt projects ``None`` as ``not-attempted`` and the internal ``attempted``
as ``unreachable`` (the answer is unknown).

Decision: A7 (architecture review of #415, 2026-12-08).  The identity service
factory, the HTTP transport and the login profile resolver are chosen by the
assembly points (``_assemble_onboarding``, the promotion in ``promoted.py`` and
the bootstrap dispatcher), never here.  A gateway built without one of them
sends nothing and records ``skipped``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from collections.abc import Callable

from mobe.identity import (
    AuthProfile,
    HttpTransport,
    IdentityCredentialPort,
    LogoutArtifacts,
    inspect_logout_artifacts,
    read_identity_snapshot,
    remove_logout_artifacts,
)

from mobe.core.edge.api.request_catalog.onboarding.state import (
    LOGOUT_KIND,
    OperationRecord,
)

_SERVICE_RESULTS = frozenset({"revoked", "refused", "unreachable", "skipped"})


class LogoutArtifactPort(Protocol):
    """Secret-free removal port from the identity domain."""

    def inspect(self, home: Path) -> LogoutArtifacts: ...

    def remove(self, home: Path) -> tuple[str, ...]: ...


class _IdentityLogoutArtifacts:
    """Default port: the identity-owned primitive, which never reads the token."""

    def inspect(self, home: Path) -> LogoutArtifacts:
        return inspect_logout_artifacts(home)

    def remove(self, home: Path) -> tuple[str, ...]:
        return remove_logout_artifacts(home)


def logout_issuer_revocation(
    identity_factory: Callable[[], IdentityCredentialPort] | None,
    *,
    home: Path,
    profile_resolver: Callable[[Path], AuthProfile] | None,
    transport: HttpTransport | None,
    lock_held: bool,
) -> str:
    """Revoke the login's refresh token at the issuer; never raises."""

    if identity_factory is None or profile_resolver is None or transport is None:
        return "skipped"
    try:
        identity = identity_factory()
    except Exception:
        return "skipped"
    try:
        try:
            issuer = read_identity_snapshot(home).issuer
            if not issuer:
                return "skipped"
            client_id = profile_resolver(home).client_id
            revoke = identity.revoke_refresh_token
        except Exception:
            return "skipped"
        try:
            result = revoke(
                home,
                issuer=issuer,
                client_id=client_id,
                transport=transport,
                lock_held=lock_held,
            )
        except Exception:
            return "unreachable"
        return result if result in _SERVICE_RESULTS else "unreachable"
    finally:
        try:
            identity.close()
        except Exception:
            pass


def _logout_operation(record: OperationRecord) -> dict[str, Any]:
    """Project one logout receipt into the declared polling variant.

    Read-only: no journal write, no credential read, and no invented failure
    detail — the receipt persists no reason, so ``failure`` stays null.
    """

    return {
        "operationId": record.operation_id,
        "kind": LOGOUT_KIND,
        "state": record.state,
        "owner": record.account_owner,
        "receiptId": record.receipt_id,
        "loggedOut": record.state == "completed",
        "removed": list(record.removed),
        "failure": None,
    }


def _logout_result(
    record: OperationRecord, *, removed: tuple[str, ...] | None = None
) -> dict[str, Any]:
    """Project one logout receipt into the declared ``LOGOUT_RESULT`` shape.

    ``removed`` stays empty for ``accepted``; a terminal receipt carries the
    labels the removal primitive actually produced.  ``issuerRevocation`` is
    the persisted revocation outcome (``OperationRecord.public_issuer_revocation``).
    """

    if record.state == "completed":
        logged_out = True
        next_action = "login"
    elif record.state == "accepted":
        logged_out = False
        next_action = "poll"
    else:
        logged_out = False
        next_action = "inspect"
    labels = record.removed if removed is None else removed
    return {
        "ok": True,
        "operationId": record.operation_id,
        "receiptId": record.receipt_id,
        "state": record.state,
        "loggedOut": logged_out,
        "removed": list(labels),
        "issuerRevocation": record.public_issuer_revocation,
        "nextAction": next_action,
    }


__all__ = [
    "LogoutArtifactPort",
    "logout_issuer_revocation",
]
