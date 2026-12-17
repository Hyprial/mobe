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

import time
from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any

from ....interface import (
    MailboxError,
    MailboxHttpRequest,
    MailboxPrincipal,
    OrgRegistryClaimResult,
    OrgRegistryError,
    OrgRegistryPrincipalMismatch,
    OrgRegistryRecord,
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
from .wire import (
    BETTERAUTH_ORG_REGISTRY_BASE_PATH,
    BetterAuthOrgRegistryWireContract,
    canonical_uid,
    parse_org_row,
)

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
        validate_locator: Callable[[str, str, str], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not isinstance(transport, HttpTransport):
            raise TypeError("transport must be an HttpTransport")
        self._home = Path(home)
        self._resolve_principal = resolve_principal
        self._wire: OrgRegistryWireContract = wire_contract or BetterAuthOrgRegistryWireContract()
        self._clock = clock
        self._validate_locator = validate_locator
        self._client = MailboxHttpClient(transport)
        self._tokens = MailboxAccessTokenProvider(
            self._home,
            transport=transport,
            acquire_lock=acquire_lock,
            busy=busy,
            wire_contract=self._wire,
            share_session=wire_contract is None and clock is time.monotonic,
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
        request = self._wire.build_claim_org(org_id, org_type)
        session, status, payload = self._send(request, timeout=timeout, accepted=(200, 201, 409))
        try:
            result = self._wire.parse_claim_org(
                requested_id=org_id,
                requested_type=org_type,
                expected_creator_uid=session.uid,
                status=status,
                payload=payload,
            )
            if self._validate_locator is not None:
                self._check_locator(result.org.org_id, result.org.join_address, session.issuer)
            return result
        except OrgRegistryError as failure:
            if isinstance(failure, OrgRegistryUnavailable):
                failure.status_code = status
            raise failure.at("org-registry") from None
        except Exception:
            raise OrgRegistryUnavailable("response-invalid", status_code=status).at("org-registry") from None

    def list_orgs(self, *, timeout: float | None = None) -> tuple[OrgRegistryRecord, ...]:
        session, status, payload = self._route("GET", timeout=timeout)
        with self._checking_reply(status):
            records = payload.get("orgs")
            if set(payload) != {"orgs"} or not isinstance(records, list):
                raise self._invalid_reply()
            by_id: dict[str, OrgRegistryRecord] = {}
            default_id = None
            for raw in records:
                record = self._record(raw, session, allow_redacted=True)
                if record.org_type == "personal" and record.creator is not None:
                    if default_id is not None and default_id != record.org_id:
                        raise self._invalid_reply()
                    default_id = record.org_id
                previous = by_id.setdefault(record.org_id, record)
                if previous != record:
                    raise self._invalid_reply()
            return tuple(by_id.values())

    def default_org(self, *, timeout: float | None = None) -> OrgRegistryRecord | None:
        return self._lookup("/default", timeout=timeout, personal_default=True)

    def get_org(self, org_id: str, *, timeout: float | None = None) -> OrgRegistryRecord | None:
        return self._lookup(self._id_path(org_id), org_id=org_id, timeout=timeout)

    def get_join_address(
        self, org_id: str, *, timeout: float | None = None,
    ) -> str | None:
        session, status, payload = self._route(
            "GET", self._id_path(org_id) + "/join-address", timeout=timeout, accepted=(200, 404),
        )
        with self._checking_reply(status):
            if self._missing(status, payload):
                return None
            if (
                set(payload) != {"id", "type", "joinAddress"} or payload["id"] != org_id
                or payload["type"] not in ("personal", "group")
            ):
                raise self._invalid_reply()
            locator = payload["joinAddress"]
            self._check_locator(org_id, locator, session.issuer)
            return locator

    def set_join_address(
        self, org_id: str, locator: str | None, *, timeout: float | None = None,
    ) -> None:
        path = self._id_path(org_id) + "/join-address"
        bound = self._resolve_bound_session()
        self._check_locator(org_id, locator, bound.issuer)
        session, status, payload = self._route(
            "POST", path, body={"joinAddress": locator}, timeout=timeout, session=bound,
        )
        with self._checking_reply(status):
            record = self._response_org(payload, session)
            if record.org_id != org_id or record.join_address != locator:
                raise self._invalid_reply()

    def delete_org(self, org_id: str, *, timeout: float | None = None) -> None:
        _, status, payload = self._route(
            "POST", self._id_path(org_id) + "/delete", body={}, timeout=timeout, accepted=(200, 404),
        )
        with self._checking_reply(status):
            if not self._missing(status, payload) and (
                set(payload) != {"id", "deleted"} or payload["id"] != org_id or payload["deleted"] is not True
            ):
                raise self._invalid_reply()

    def upsert_self(self, org_id: str, *, timeout: float | None = None) -> None:
        session, status, payload = self._route(
            "POST", self._id_path(org_id) + "/members/self", body={}, timeout=timeout, accepted=(200, 201),
        )
        with self._checking_reply(status):
            self._check_pair(payload, org_id, session.uid, "created")
            if payload["created"] != (status == 201):
                raise self._invalid_reply()

    def delete_self(self, org_id: str, *, timeout: float | None = None) -> None:
        session, status, payload = self._route(
            "POST", self._id_path(org_id) + "/members/self/delete", body={}, timeout=timeout,
        )
        with self._checking_reply(status):
            self._check_pair(payload, org_id, session.uid, "deleted")

    def remove_member(self, org_id: str, member_uid: str, *, timeout: float | None = None) -> None:
        if (
            not isinstance(member_uid, str) or not 1 <= len(member_uid) <= 128
            or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in member_uid)
        ):
            raise ValueError("member_uid is invalid")
        _, status, payload = self._route(
            "POST", self._id_path(org_id) + "/members/remove",
            body={"memberUid": member_uid}, timeout=timeout,
        )
        with self._checking_reply(status):
            self._check_pair(payload, org_id, member_uid, "deleted", exact_uid=True)

    def _lookup(self, path, *, org_id=None, timeout=None, personal_default=False):
        session, status, payload = self._route("GET", path, timeout=timeout, accepted=(200, 404))
        with self._checking_reply(status):
            if self._missing(status, payload):
                return None
            record = self._response_org(payload, session, allow_redacted=True)
            if org_id is not None and record.org_id != org_id:
                raise self._invalid_reply()
            if personal_default and (record.org_type != "personal" or record.creator is None):
                raise self._invalid_reply()
            return record

    def _response_org(self, payload, session, *, allow_redacted=False):
        if set(payload) != {"org"}:
            raise self._invalid_reply()
        return self._record(payload["org"], session, allow_redacted=allow_redacted)

    def _record(self, raw, session, *, allow_redacted):
        record = parse_org_row(raw, expected_creator_uid=session.uid, allow_redacted=allow_redacted)
        self._check_locator(record.org_id, record.join_address, session.issuer)
        return record

    def _check_locator(self, org_id, locator, issuer):
        if locator is None:
            return
        if not isinstance(locator, str) or self._validate_locator is None:
            raise self._invalid_reply()
        try:
            self._validate_locator(locator, org_id, issuer)
        except ValueError:
            raise self._invalid_reply() from None

    def _check_pair(self, payload, org_id, uid, flag, *, exact_uid=False):
        if set(payload) != {"orgId", "memberUid", flag} or payload["orgId"] != org_id:
            raise self._invalid_reply()
        returned_uid = payload["memberUid"]
        if not isinstance(returned_uid, str) or type(payload[flag]) is not bool:
            raise self._invalid_reply()
        if exact_uid:
            matches = returned_uid == uid
        else:
            matches = returned_uid == canonical_uid(uid)
        if not matches:
            raise self._invalid_reply()

    @staticmethod
    def _id_path(org_id: str) -> str:
        if not is_canonical_uuid4(org_id):
            raise ValueError("org_id must be a canonical lowercase UUID4")
        return f"/{org_id}"

    def _missing(self, status, payload):
        if status == 404 and payload.get("error") != "org_not_found":
            raise self._invalid_reply()
        return status == 404

    @staticmethod
    def _invalid_reply(status: int | None = None):
        return OrgRegistryUnavailable("response-invalid", status_code=status).at("org-registry")

    @staticmethod
    @contextmanager
    def _checking_reply(status: int):
        try:
            yield
        except OrgRegistryUnavailable as failure:
            failure.status_code = status
            raise

    def _route(self, method, suffix="", *, body=None, timeout=None, accepted=(200,), session=None):
        request = MailboxHttpRequest(
            method=method,
            path=f"{BETTERAUTH_ORG_REGISTRY_BASE_PATH}/orgs{suffix}",
            json_body=body,
        )
        bound, status, payload = self._send(request, timeout=timeout, accepted=accepted, session=session)
        if not isinstance(payload, dict):
            raise self._invalid_reply(status)
        return bound, status, payload

    def _send(self, request, *, timeout, accepted, session=None):
        remaining = self._deadline_remaining(timeout)
        session = session or self._resolve_bound_session()
        for attempt in range(2):
            try:
                token = self._tokens.access_token_for(
                    session, remaining=remaining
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
                status = getattr(failure, "status_code", None)
                raise map_mailbox_error(failure, status_code=status).at("org-registry") from None
            self._recheck(session)
            wire_error = (
                payload.get("error")
                if isinstance(payload, dict) and isinstance(payload.get("error"), str)
                else None
            )
            if status == 401:
                self._tokens.invalidate(session, token)
                if attempt == 0 and wire_error != "token_client_not_allowed":
                    continue
            if status in accepted:
                return session, status, payload
            raise map_registry_http_status_error(
                status, payload, headers=headers
            ).at("org-registry") from None
        raise OrgRegistryUnavailable("retry-exhausted").at("org-registry")


__all__ = ["OrgRegistryClaimService"]
