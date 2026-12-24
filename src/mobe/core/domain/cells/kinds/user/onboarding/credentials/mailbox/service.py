"""Credential-boundary implementation of ``OrgRequestMailboxPort``.

Decisions recorded here instead of inline:

* Composition root injects ``home``, ``resolve_principal``, ``HttpTransport``,
  lock hooks, and ``MailboxWireContract``.  Resident callers never pass a URL,
  issuer, transport, token, or capability.
* ``create_mailbox`` accepts ``org_id`` only for local 0600 capability
  binding/recovery; ``lookup_mailbox_for_org`` recovers ``MailboxCreated``
  after a crash before org-meta commit; ``post_request`` sends structured
  ``(device_public_key, nonce)`` while BetterAuth mints the signed proof JWT;
  ``reply_request`` validates the explicit ``decision`` allowlist
  (``approved``/``approve`` + ``reply_ciphertext`` or ``rejected``/``refuse`` +
  ``reason``/``error_code`` + optional ``retry_after_ms``).
* Defaults to ``BetterAuthMailboxWireContract`` implementing the BetterAuth
  HTTP v1.2 mailbox contract.  HTTP 401 ``token_client_not_allowed`` is
  terminal (no refresh retry) and surfaces as ``MailboxNotLoggedIn``.
* User-plane calls (``create_mailbox``, ``post_request``, ``read_request``) use
  only credential-layer ``mobe`` access tokens with pre/post ``generation`` and
  ``uid`` rechecks, and retry once with a forced refresh on HTTP 401.
* Cause (2026-12-10): a user-plane request that fails carries the step it was
  in (``discovery``, ``token`` from the credential layer, ``mailbox`` from
  here), so the caller can report which issuer request ran out or was
  refused.  The step is a closed word; nothing from the request or the
  answer is kept.
* Authority-plane calls (``list_requests``, ``reply_request``,
  ``close_mailbox``) use only the independent authority-private capability
  loaded from ``capability.py`` and never touch user login tokens.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
import time
from typing import Any

from ...home_binding import normalize_issuer
from ....interface import (
    LocalMailbox,
    mailbox_purpose,
    MailboxClosed,
    MailboxCreated,
    MailboxError,
    MailboxHttpRequest,
    MailboxPrincipal,
    MailboxPrincipalMismatch,
    MailboxReplyReceipt,
    MailboxRequestPage,
    MailboxRequestReceipt,
    MailboxRequestView,
    MailboxUnavailable,
    MailboxWireContract,
)
from ...ports import HttpTransport
from .auth import (
    BoundSession,
    MailboxAccessTokenProvider,
    recheck_bound_session,
    verify_bound_home_session,
)
from .capability import (
    capability_usable,
    delete_capability,
    list_local_mailboxes,
    load_capability,
    lookup_mailbox_record_for_org,
    save_capability,
)
from .client import MailboxHttpClient
from .errors import map_http_status_error
from .wire import BetterAuthMailboxWireContract

_DEFAULT_TIMEOUT_S = 30.0
_MAX_ID_LEN = 512
_MAX_KEY_LEN = 4096
_MAX_CIPHERTEXT_LEN = 65536


def _require_text(name: str, value: object, *, max_len: int) -> str:
    if not isinstance(value, str) or not value.strip() or value.strip() != value:
        raise ValueError(f"{name} must be a non-empty trimmed string")
    if len(value) > max_len or any(ord(ch) < 0x20 for ch in value):
        raise ValueError(f"{name} is invalid")
    return value


def _require_timeout(timeout: float | None) -> float:
    effective = _DEFAULT_TIMEOUT_S if timeout is None else timeout
    if isinstance(effective, bool) or not isinstance(effective, (int, float)) or effective <= 0:
        raise ValueError("timeout must be a positive number")
    return float(effective)


def _validate_reply_args(
    *,
    decision: str,
    reply_ciphertext: str | None,
    reason: str | None,
    error_code: str | None,
    retry_after_ms: int | None,
) -> tuple[str, str | None, str | None, int | None]:
    if reason is not None and error_code is not None and reason != error_code:
        raise ValueError("reason and error_code must match when both are supplied")
    effective_reason = reason if reason is not None else error_code
    if decision in ("approved", "approve"):
        cleaned_ct = _require_text(
            "reply_ciphertext", reply_ciphertext, max_len=_MAX_CIPHERTEXT_LEN
        )
        if effective_reason is not None or retry_after_ms is not None:
            raise ValueError("approved reply must not include reason, error_code, or retry_after_ms")
        return "approved", cleaned_ct, None, None
    if decision in ("rejected", "refuse"):
        cleaned_code = _require_text("reason", effective_reason, max_len=128)
        if reply_ciphertext is not None:
            raise ValueError("rejected reply must not include reply_ciphertext")
        if retry_after_ms is not None and (
            type(retry_after_ms) is not int or retry_after_ms < 0
        ):
            raise ValueError("retry_after_ms must be a non-negative integer")
        return "rejected", None, cleaned_code, retry_after_ms
    raise ValueError("decision must be 'approve', 'approved', 'refuse', or 'rejected'")


class OrgRequestMailboxService:
    """Credential-owned BetterAuth mailbox client implementing ``OrgRequestMailboxPort``."""

    def __init__(
        self,
        home: Path,
        *,
        resolve_principal: Callable[[], MailboxPrincipal],
        transport: HttpTransport,
        acquire_lock: Callable[[float | None], AbstractContextManager[Any]],
        busy: type[BaseException],
        wire_contract: MailboxWireContract | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not isinstance(transport, HttpTransport):
            raise TypeError("transport must be an HttpTransport")
        self._home = Path(home)
        self._resolve_principal = resolve_principal
        self._wire = wire_contract or BetterAuthMailboxWireContract()
        self._clock = clock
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

    def _resolve_bound_session(self, *, require_generation: bool) -> BoundSession:
        try:
            principal = self._resolve_principal()
        except MailboxError:
            raise
        except Exception:
            raise MailboxPrincipalMismatch("principal-unavailable") from None
        if not isinstance(principal, MailboxPrincipal):
            raise MailboxPrincipalMismatch("principal-unavailable")
        return verify_bound_home_session(
            self._home, principal, require_generation=require_generation
        )

    def _send_user_request(
        self,
        request: MailboxHttpRequest,
        *,
        remaining: Callable[[], float],
    ) -> tuple[BoundSession, int, Any, dict[str, str]]:
        session = self._resolve_bound_session(require_generation=True)
        for attempt in range(2):
            token = self._tokens.access_token_for(
                session, remaining=remaining
            )
            recheck_bound_session(self._home, session)
            try:
                status, payload, headers = self._client.send_json(
                    issuer=session.issuer,
                    request=request,
                    auth_header=("Authorization", f"Bearer {token}"),
                    timeout=remaining(),
                )
            except MailboxError as failure:
                raise failure.at("mailbox") from None
            recheck_bound_session(self._home, session)
            wire_error = (
                payload.get("error")
                if isinstance(payload, dict) and isinstance(payload.get("error"), str)
                else None
            )
            if status == 401:
                self._tokens.invalidate(session, token)
                if attempt == 0 and wire_error != "token_client_not_allowed":
                    continue
            if not (200 <= status < 300):
                raise map_http_status_error(
                    status, payload, auth_plane="user", headers=headers
                ) from None
            return session, status, payload, headers
        raise MailboxUnavailable("retry-exhausted")

    def _send_authority_request(
        self,
        mailbox_id: str,
        request: MailboxHttpRequest,
        *,
        remaining: Callable[[], float],
    ) -> tuple[BoundSession, int, Any, dict[str, str]]:
        session = self._resolve_bound_session(require_generation=False)
        stored = load_capability(
            self._home,
            issuer=session.issuer,
            uid=session.uid,
            owner=session.owner,
            mailbox_id=mailbox_id,
        )
        auth_header = self._wire.authority_auth_header(stored.capability)
        status, payload, headers = self._client.send_json(
            issuer=session.issuer,
            request=request,
            auth_header=auth_header,
            timeout=remaining(),
        )
        after = self._resolve_bound_session(require_generation=False)
        if (after.issuer, after.uid, after.owner) != (
            session.issuer,
            session.uid,
            session.owner,
        ):
            raise MailboxPrincipalMismatch("identity-changed")
        if not (200 <= status < 300):
            raise map_http_status_error(
                status, payload, auth_plane="authority", headers=headers
            ) from None
        return session, status, payload, headers

    def create_mailbox(
        self, org_id: str, *, timeout: float | None = None
    ) -> MailboxCreated:
        cleaned_org = _require_text("org_id", org_id, max_len=_MAX_ID_LEN)
        remaining = self._deadline_remaining(timeout)
        http_req = self._wire.build_create_mailbox(mailbox_purpose(cleaned_org))
        session, status, payload, _headers = self._send_user_request(
            http_req, remaining=remaining
        )
        try:
            created, capability = self._wire.parse_create_mailbox(
                session.issuer, status, payload
            )
        except MailboxError:
            raise
        except Exception:
            raise MailboxUnavailable("response-invalid") from None
        if not isinstance(capability, str) or not capability:
            raise MailboxUnavailable("response-invalid")
        if normalize_issuer(created.issuer) != session.issuer:
            raise MailboxPrincipalMismatch("issuer-differs")
        normalized_created = MailboxCreated(
            mailbox_id=created.mailbox_id,
            issuer=session.issuer,
            created_at_ms=created.created_at_ms,
            expires_at_ms=created.expires_at_ms,
        )
        save_capability(
            self._home,
            issuer=session.issuer,
            uid=session.uid,
            owner=session.owner,
            org_id=cleaned_org,
            created=normalized_created,
            capability=capability,
        )
        return normalized_created

    def lookup_mailbox_for_org(self, org_id: str) -> MailboxCreated | None:
        cleaned_org = _require_text("org_id", org_id, max_len=_MAX_ID_LEN)
        session = self._resolve_bound_session(require_generation=False)
        return lookup_mailbox_record_for_org(
            self._home,
            issuer=session.issuer,
            uid=session.uid,
            owner=session.owner,
            org_id=cleaned_org,
        )

    def local_mailboxes(self) -> tuple[LocalMailbox, ...]:
        """Every mailbox this account's home can still operate, without its capability."""

        session = self._resolve_bound_session(require_generation=False)
        return list_local_mailboxes(
            self._home, issuer=session.issuer, uid=session.uid, owner=session.owner
        )

    def holds_mailbox(self, mailbox_id: str) -> bool:
        """Whether this home has a usable credential; one that cannot be read now raises."""

        session = self._resolve_bound_session(require_generation=False)
        return capability_usable(
            self._home, issuer=session.issuer, uid=session.uid, owner=session.owner, mailbox_id=mailbox_id
        )

    def post_request(
        self,
        mailbox_id: str,
        *,
        device_public_key: str,
        nonce: str,
        timeout: float | None = None,
    ) -> MailboxRequestReceipt:
        cleaned_mailbox = _require_text("mailbox_id", mailbox_id, max_len=_MAX_ID_LEN)
        cleaned_key = _require_text(
            "device_public_key", device_public_key, max_len=_MAX_KEY_LEN
        )
        cleaned_nonce = _require_text("nonce", nonce, max_len=_MAX_ID_LEN)
        remaining = self._deadline_remaining(timeout)
        http_req = self._wire.build_post_request(
            cleaned_mailbox,
            device_public_key=cleaned_key,
            nonce=cleaned_nonce,
        )
        _session, status, payload, _headers = self._send_user_request(
            http_req, remaining=remaining
        )
        try:
            receipt = self._wire.parse_post_request(cleaned_mailbox, status, payload)
        except MailboxError:
            raise
        except Exception:
            raise MailboxUnavailable("response-invalid") from None
        if receipt.mailbox_id != cleaned_mailbox:
            raise MailboxUnavailable("mailbox-mismatch")
        return receipt

    def read_request(
        self,
        mailbox_id: str,
        request_id: str,
        *,
        timeout: float | None = None,
    ) -> MailboxRequestView:
        cleaned_mailbox = _require_text("mailbox_id", mailbox_id, max_len=_MAX_ID_LEN)
        cleaned_request = _require_text("request_id", request_id, max_len=_MAX_ID_LEN)
        remaining = self._deadline_remaining(timeout)
        http_req = self._wire.build_read_request(cleaned_mailbox, cleaned_request)
        _session, status, payload, _headers = self._send_user_request(
            http_req, remaining=remaining
        )
        try:
            view = self._wire.parse_read_request(
                cleaned_mailbox, cleaned_request, status, payload
            )
        except MailboxError:
            raise
        except Exception:
            raise MailboxUnavailable("response-invalid") from None
        if view.mailbox_id != cleaned_mailbox:
            raise MailboxUnavailable("mailbox-mismatch")
        if view.request_id != cleaned_request:
            raise MailboxUnavailable("request-mismatch")
        return view

    def list_requests(
        self,
        mailbox_id: str,
        *,
        status: str = "pending",
        cursor: str | None = None,
        limit: int | None = None,
        timeout: float | None = None,
    ) -> MailboxRequestPage:
        cleaned_mailbox = _require_text("mailbox_id", mailbox_id, max_len=_MAX_ID_LEN)
        if status not in ("pending", "all"):
            raise ValueError("status must be 'pending' or 'all'")
        if cursor is not None:
            _require_text("cursor", cursor, max_len=_MAX_ID_LEN)
        if limit is not None and (type(limit) is not int or limit <= 0):
            raise ValueError("limit must be a positive integer")
        remaining = self._deadline_remaining(timeout)
        http_req = self._wire.build_list_requests(
            cleaned_mailbox, status=status, cursor=cursor, limit=limit
        )
        _session, status, payload, _headers = self._send_authority_request(
            cleaned_mailbox, http_req, remaining=remaining
        )
        try:
            page = self._wire.parse_list_requests(cleaned_mailbox, status, payload)
        except MailboxError:
            raise
        except Exception:
            raise MailboxUnavailable("response-invalid") from None
        if page.mailbox_id != cleaned_mailbox:
            raise MailboxUnavailable("mailbox-mismatch")
        if any(item.mailbox_id != cleaned_mailbox for item in page.items):
            raise MailboxUnavailable("mailbox-mismatch")
        return page

    def reply_request(
        self,
        mailbox_id: str,
        request_id: str,
        *,
        decision: str,
        reply_ciphertext: str | None = None,
        reason: str | None = None,
        error_code: str | None = None,
        retry_after_ms: int | None = None,
        timeout: float | None = None,
    ) -> MailboxReplyReceipt:
        cleaned_mailbox = _require_text("mailbox_id", mailbox_id, max_len=_MAX_ID_LEN)
        cleaned_request = _require_text("request_id", request_id, max_len=_MAX_ID_LEN)
        checked_decision, checked_ct, checked_code, checked_retry = _validate_reply_args(
            decision=decision,
            reply_ciphertext=reply_ciphertext,
            reason=reason,
            error_code=error_code,
            retry_after_ms=retry_after_ms,
        )
        remaining = self._deadline_remaining(timeout)
        http_req = self._wire.build_reply_request(
            cleaned_mailbox,
            cleaned_request,
            decision=checked_decision,
            reply_ciphertext=checked_ct,
            error_code=checked_code,
            retry_after_ms=checked_retry,
        )
        _session, status, payload, _headers = self._send_authority_request(
            cleaned_mailbox, http_req, remaining=remaining
        )
        try:
            receipt = self._wire.parse_reply_request(
                cleaned_mailbox, cleaned_request, status, payload
            )
        except MailboxError:
            raise
        except Exception:
            raise MailboxUnavailable("response-invalid") from None
        if receipt.mailbox_id != cleaned_mailbox:
            raise MailboxUnavailable("mailbox-mismatch")
        if receipt.request_id != cleaned_request:
            raise MailboxUnavailable("request-mismatch")
        return receipt

    def close_mailbox(
        self,
        mailbox_id: str,
        *,
        timeout: float | None = None,
        forget_capability: bool = True,
    ) -> MailboxClosed:
        cleaned_mailbox = _require_text("mailbox_id", mailbox_id, max_len=_MAX_ID_LEN)
        remaining = self._deadline_remaining(timeout)
        http_req = self._wire.build_close_mailbox(cleaned_mailbox)
        session, status, payload, _headers = self._send_authority_request(
            cleaned_mailbox, http_req, remaining=remaining
        )
        try:
            closed = self._wire.parse_close_mailbox(cleaned_mailbox, status, payload)
        except MailboxError:
            raise
        except Exception:
            raise MailboxUnavailable("response-invalid") from None
        if closed.mailbox_id != cleaned_mailbox:
            raise MailboxUnavailable("mailbox-mismatch")
        if forget_capability:
            delete_capability(
                self._home, issuer=session.issuer, mailbox_id=cleaned_mailbox
            )
        return closed

    def forget_mailbox_capability(self, mailbox_id: str) -> bool:
        cleaned_mailbox = _require_text("mailbox_id", mailbox_id, max_len=_MAX_ID_LEN)
        session = self._resolve_bound_session(require_generation=False)
        return delete_capability(
            self._home, issuer=session.issuer, mailbox_id=cleaned_mailbox
        )


__all__ = ["OrgRequestMailboxService"]
