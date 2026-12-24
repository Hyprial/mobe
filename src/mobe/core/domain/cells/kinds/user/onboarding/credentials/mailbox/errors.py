"""Closed error translation for credential-side mailbox operations.

Decisions recorded here instead of inline:

* Every failure raises a closed ``MailboxError`` with ``from None`` so no raw
  exception message, refresh/access token, authority capability, ciphertext,
  or upstream response body can escape through ``__cause__`` or error text.
* A busy sign-in service is ``MailboxUnavailable("login-busy")`` and not
  ``MailboxRateLimited`` (#2504): the latter means that the mailbox service
  refused this account and makes callers say that the user asked too often.
"""

from __future__ import annotations

from typing import Any

from ....interface import (
    MailboxClosedError,
    MailboxConflict,
    MailboxError,
    MailboxNotFound,
    MailboxNotLoggedIn,
    MailboxPrincipalMismatch,
    MailboxRateLimited,
    MailboxUnauthorized,
    MailboxUnavailable,
)
from ...ports import IdentityError
from ..refresh import RefreshBusy, RefreshError

_RELOGIN_CODES = {
    "NOT_LOGGED_IN": "no-credential",
    "CREDENTIAL_UNREADABLE": "credential-unreadable",
    "CREDENTIAL_UNPARSEABLE": "credential-unreadable",
    "REFRESH_INTERRUPTED": "relogin-required",
}
_MISMATCH_CODES = {
    "CREDENTIAL_ISSUER_MISMATCH": "credential-issuer-differs",
    "CREDENTIAL_WRITE_CONFLICT": "identity-changed",
}


def map_refresh_error(error: IdentityError, *, intent_kept: bool) -> MailboxError:
    """Translate an identity/refresh failure into a secret-free mailbox error."""

    refused = isinstance(error, RefreshError) and error.oauth_refused
    if error.code == "REFRESH_FAILED" and refused:
        return MailboxNotLoggedIn("refresh-refused")
    if error.code in _RELOGIN_CODES:
        return MailboxNotLoggedIn(_RELOGIN_CODES[error.code])
    if error.code in _MISMATCH_CODES:
        return MailboxPrincipalMismatch(_MISMATCH_CODES[error.code])
    if intent_kept:
        return MailboxNotLoggedIn("relogin-required")
    if isinstance(error, RefreshBusy):
        return MailboxUnavailable("login-busy")
    if error.code == "REFRESH_FAILED":
        return MailboxUnavailable("refresh-unanswered")
    return MailboxUnavailable("issuer-unreachable")


def _parse_non_negative_int_header(value: str | None) -> int | None:
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _extract_retry_after_ms(
    payload: Any, headers: dict[str, str] | None = None
) -> int | None:
    if isinstance(payload, dict):
        raw_ms = payload.get("retryAfterMs")
        if type(raw_ms) is int and raw_ms >= 0:
            return raw_ms
        raw_sec = payload.get("retryAfterSeconds")
        if type(raw_sec) is int and raw_sec >= 0:
            return raw_sec * 1000
    if headers:
        for header_name in ("retry-after", "x-retry-after"):
            seconds = _parse_non_negative_int_header(headers.get(header_name))
            if seconds is not None:
                return seconds * 1000
    return None


def map_http_status_error(
    status: int,
    payload: Any,
    *,
    auth_plane: str,
    headers: dict[str, str] | None = None,
) -> MailboxError:
    """Map an error HTTP status into a closed ``MailboxError`` without echoing body text."""

    wire_error = (
        payload.get("error")
        if isinstance(payload, dict) and isinstance(payload.get("error"), str)
        else None
    )
    if status == 400:
        return MailboxUnavailable("invalid-request", remote_error=wire_error)
    if status == 401:
        if auth_plane == "user":
            detail = "token-client-not-allowed" if wire_error == "token_client_not_allowed" else "relogin-required"
            return MailboxNotLoggedIn(detail, remote_error=wire_error)
        return MailboxUnauthorized(
            f"{auth_plane}-unauthenticated", remote_error=wire_error
        )
    if status == 403:
        return MailboxUnauthorized(f"{auth_plane}-forbidden", remote_error=wire_error)
    if status == 404:
        if wire_error == "mailbox_not_found":
            return MailboxNotFound("mailbox-not-found", remote_error="mailbox_not_found")
        if wire_error == "request_not_found":
            return MailboxNotFound("request-not-found", remote_error="request_not_found")
        return MailboxNotFound("not-found")
    if status == 409:
        if wire_error == "mailbox_limit_reached":
            return MailboxConflict(
                "mailbox-limit-reached",
                status_code=409,
                remote_error="mailbox_limit_reached",
            )
        if wire_error == "request_not_pending":
            remote_status = (
                payload.get("status")
                if isinstance(payload, dict) and isinstance(payload.get("status"), str)
                else None
            )
            return MailboxConflict(
                "request-not-pending",
                remote_status=remote_status,
                status_code=409,
                remote_error="request_not_pending",
            )
        return MailboxConflict("state-conflict", status_code=409)
    if status == 410:
        if wire_error == "request_expired":
            return MailboxClosedError(
                "request-expired",
                status_code=410,
                remote_error="request_expired",
            )
        if wire_error == "mailbox_closed":
            return MailboxClosedError(
                "mailbox-closed",
                status_code=410,
                remote_error="mailbox_closed",
            )
        return MailboxClosedError("mailbox-closed", status_code=410)
    if status == 429:
        detail = "mailbox-full" if wire_error == "mailbox_full" else "rate-limited"
        return MailboxRateLimited(
            detail,
            retry_after_ms=_extract_retry_after_ms(payload, headers),
            remote_error=wire_error,
        )
    if 500 <= status < 600:
        return MailboxUnavailable("server-error")
    return MailboxUnavailable("unexpected-status")


__all__ = ["map_http_status_error", "map_refresh_error"]
