# Decision record (E1 credential-boundary org-registry claim service, 2026-12-14):
# - Reuses MailboxAccessTokenProvider (audience="mobe", IdentityTransactionLock,
#   in-memory per-session token cache), MailboxHttpClient (redirect-refusing,
#   origin-pinned HttpTransport), verify_bound_home_session, recheck_bound_session,
#   and the 30 s default timeout.
# - Retries once with a forced refresh on HTTP 401 unless remote error is
#   ``token_client_not_allowed`` (terminal).
# - Verifies bound (issuer, uid, owner, generation) before sending and after
#   receiving every response, failing closed on logout/relogin mid-flight.
# - Never exposes tokens, refresh tokens, URLs, or caller-supplied creator IDs.
"""Credential-boundary implementation of ``OrgRegistryClaimPort``."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
import time
from typing import Any

from ....interface import (
    MailboxError,
    MailboxPrincipal,
    OrgRegistryClaimResult,
    OrgRegistryError,
    OrgRegistryPrincipalMismatch,
    OrgRegistryType,
    OrgRegistryUnavailable,
    OrgRegistryWireContract,
    is_canonical_uuid4,
)
from ...ports import HttpTransport
from ..mailbox.auth import (
    BoundSession,
    MailboxAccessTokenProvider,
    recheck_bound_session,
    verify_bound_home_session,
)
from ..mailbox.client import MailboxHttpClient
from .errors import map_mailbox_error, map_registry_http_status_error
from .wire import BetterAuthOrgRegistryWireContract

_DEFAULT_TIMEOUT_S = 30.0
_VALID_TYPES = frozenset({"personal", "group"})


def _require_timeout(timeout: float | None) -> float:
    effective = _DEFAULT_TIMEOUT_S if timeout is None else timeout
    if isinstance(effective, bool) or not isinstance(effective, (int, float)) or effective <= 0:
        raise ValueError("timeout must be a positive number")
    return float(effective)


class OrgRegistryClaimService:
    """Credential-owned BetterAuth org-registry client implementing ``OrgRegistryClaimPort``."""

    def __init__(
        self,
        home: Path,
        *,
        resolve_principal: Callable[[], MailboxPrincipal],
        transport: HttpTransport,
        acquire_lock: Callable[[float | None], AbstractContextManager[Any]],
        busy: type[BaseException],
        wire_contract: OrgRegistryWireContract | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not isinstance(transport, HttpTransport):
            raise TypeError("transport must be an HttpTransport")
        self._home = Path(home)
        self._resolve_principal = resolve_principal
        self._wire: OrgRegistryWireContract = wire_contract or BetterAuthOrgRegistryWireContract()
        self._clock = clock
        self._client = MailboxHttpClient(transport)
        self._tokens = MailboxAccessTokenProvider(
            self._home,
            transport=transport,
            acquire_lock=acquire_lock,
            busy=busy,
            wire_contract=self._wire,
            clock=clock,
        )

    def _deadline_remaining(self, timeout: float | None) -> Callable[[], float]:
        deadline = self._clock() + _require_timeout(timeout)

        def remaining() -> float:
            return max(0.0, deadline - self._clock())

        return remaining

    def _resolve_bound_session(self) -> BoundSession:
        try:
            principal = self._resolve_principal()
        except OrgRegistryError:
            raise
        except MailboxError as failure:
            raise map_mailbox_error(failure) from None
        except Exception:
            raise OrgRegistryPrincipalMismatch("principal-unavailable") from None
        if not isinstance(principal, MailboxPrincipal):
            raise OrgRegistryPrincipalMismatch("principal-unavailable")
        try:
            return verify_bound_home_session(
                self._home, principal, require_generation=True
            )
        except MailboxError as failure:
            raise map_mailbox_error(failure) from None

    def _recheck(self, session: BoundSession) -> None:
        try:
            recheck_bound_session(self._home, session)
        except MailboxError as failure:
            raise map_mailbox_error(failure) from None

    def claim_org(
        self,
        org_id: str,
        *,
        org_type: OrgRegistryType = "group",
        timeout: float | None = None,
    ) -> OrgRegistryClaimResult:
        if not is_canonical_uuid4(org_id):
            raise ValueError("org_id must be a canonical lowercase UUID4")
        if org_type not in _VALID_TYPES:
            raise ValueError("org_type must be 'personal' or 'group'")
        remaining = self._deadline_remaining(timeout)
        request = self._wire.build_claim_org(org_id, org_type)
        session = self._resolve_bound_session()

        for attempt in range(2):
            try:
                token = self._tokens.access_token_for(
                    session, remaining=remaining, force_refresh=(attempt == 1)
                )
            except MailboxError as failure:
                raise map_mailbox_error(failure) from None
            self._recheck(session)
            try:
                status, payload, headers = self._client.send_json(
                    issuer=session.issuer,
                    request=request,
                    auth_header=("Authorization", f"Bearer {token}"),
                    timeout=remaining(),
                )
            except MailboxError as failure:
                raise map_mailbox_error(failure).at("org-registry") from None
            self._recheck(session)
            wire_error = (
                payload.get("error")
                if isinstance(payload, dict) and isinstance(payload.get("error"), str)
                else None
            )
            if status == 401:
                self._tokens.invalidate(session)
                if attempt == 0 and wire_error != "token_client_not_allowed":
                    continue
            if status in (200, 201, 409):
                try:
                    return self._wire.parse_claim_org(
                        requested_id=org_id,
                        requested_type=org_type,
                        expected_creator_uid=session.uid,
                        status=status,
                        payload=payload,
                    )
                except OrgRegistryError as failure:
                    raise failure.at("org-registry") from None
                except Exception:
                    raise OrgRegistryUnavailable("response-invalid").at(
                        "org-registry"
                    ) from None
            raise map_registry_http_status_error(
                status, payload, headers=headers
            ).at("org-registry") from None
        raise OrgRegistryUnavailable("retry-exhausted").at("org-registry")


__all__ = ["OrgRegistryClaimService"]
