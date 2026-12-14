# Decision record (E1 BetterAuth org-registry error translation, 2026-12-14):
# - Translates reused credential/transport MailboxError failures and HTTP error
#   statuses into closed-vocabulary, secret-free OrgRegistryError exceptions
#   raised with ``from None`` so no token or upstream body can leak.
"""Closed error translation for credential-side org-registry operations."""

from __future__ import annotations

from typing import Any

from ....interface import (
    MailboxError,
    MailboxNotLoggedIn,
    MailboxPrincipalMismatch,
    MailboxRateLimited,
    MailboxUnauthorized,
    OrgRegistryError,
    OrgRegistryInvalidRequest,
    OrgRegistryNotLoggedIn,
    OrgRegistryPrincipalMismatch,
    OrgRegistryRateLimited,
    OrgRegistryUnauthorized,
    OrgRegistryUnavailable,
)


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


def map_mailbox_error(error: MailboxError, *, status_code: int | None = None) -> OrgRegistryError:
    """Translate a reused credential/transport ``MailboxError`` into ``OrgRegistryError``."""

    mapped: OrgRegistryError
    if isinstance(error, MailboxNotLoggedIn):
        mapped = OrgRegistryNotLoggedIn(error.detail, remote_error=error.remote_error)
    elif isinstance(error, MailboxPrincipalMismatch):
        mapped = OrgRegistryPrincipalMismatch(
            error.detail, remote_error=error.remote_error
        )
    elif isinstance(error, MailboxUnauthorized):
        mapped = OrgRegistryUnauthorized(error.detail, remote_error=error.remote_error)
    elif isinstance(error, MailboxRateLimited):
        mapped = OrgRegistryRateLimited(
            error.detail,
            retry_after_ms=error.retry_after_ms,
            remote_error=error.remote_error,
        )
    else:
        mapped = OrgRegistryUnavailable(
            error.detail, remote_error=error.remote_error, status_code=status_code,
        )
    return mapped.at(error.step)


def map_registry_http_status_error(
    status: int,
    payload: Any,
    *,
    headers: dict[str, str] | None = None,
) -> OrgRegistryError:
    """Map an HTTP error status into a closed ``OrgRegistryError`` without echoing body text."""

    wire_error = (
        payload.get("error")
        if isinstance(payload, dict) and isinstance(payload.get("error"), str)
        else None
    )
    if status == 400:
        return OrgRegistryInvalidRequest("invalid-request", remote_error=wire_error)
    if status == 401:
        detail = (
            "token-client-not-allowed"
            if wire_error == "token_client_not_allowed"
            else "relogin-required"
        )
        return OrgRegistryNotLoggedIn(detail, remote_error=wire_error)
    if status == 403:
        return OrgRegistryUnauthorized("forbidden", remote_error=wire_error)
    if status == 404 and wire_error == "org_not_found":
        return OrgRegistryUnavailable(
            "organization-not-registered", remote_error=wire_error, status_code=status,
        )
    if status == 429:
        return OrgRegistryRateLimited(
            "rate-limited",
            retry_after_ms=_extract_retry_after_ms(payload, headers),
            remote_error=wire_error,
        )
    if 500 <= status < 600:
        return OrgRegistryUnavailable("server-error", status_code=status)
    return OrgRegistryUnavailable("unexpected-status", status_code=status)


__all__ = ["map_mailbox_error", "map_registry_http_status_error"]
