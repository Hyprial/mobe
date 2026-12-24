"""User Cell validation, owner-home admission, and secret-free org-request mailbox port.

Decisions recorded here instead of inline:

* Authority-private capabilities stay inside the credential boundary (0600
  private atomic storage keyed by a hash digest, never interpolating external
  IDs into filesystem paths).  The public port returns only secret-free
  metadata and opaque payload fields marked ``repr=False``.
* ``create_mailbox`` accepts ``org_id`` (the org's ``space_id``) only for local
  capability binding/recovery and never transmits it over HTTP;
  ``lookup_mailbox_for_org`` recovers the bound ``MailboxCreated`` after a
  crash before local org-meta commit; requester and authority DTOs use explicit
  allowlist fields with zero ``**meta`` or arbitrary body passthrough.
* Resident callers never pass a URL, issuer, ``HttpTransport``, access/refresh
  token, or authority capability; the composition root binds those inside the
  port instance built by the factory.
* HTTP routes, JWT claim rules, and JSON schemas are injected via
  ``MailboxWireContract`` (defaulting to the BetterAuth HTTP v1.1 wire adapter).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from mobe.kernel import ipc_errors

from .identity_mode import OIDC_IDENTITY_MODE as OIDC_IDENTITY_MODE
from .impl.devices import DeviceEvent, DeviceRegistry
from .impl.document import (
    is_user_home,
    user_identity_error,
    validate_user_cell,
    validate_user_document,
)
from .impl.handoff import DeviceReceiver, operation_identity
from .impl.journal import HandoffJournal, OutboundAttempts
from .impl.proofs import (
    digest as delivery_digest,
    sign as sign_device_proof,
    verify as verify_device_proof,
)
from .impl.records import OwnerDeviceApprovals, OwnerDeviceRecords
from .impl.selection import ReceivingDevice
from .org_registry_types import (
    OrgRegistryClaimOutcome,
    OrgRegistryClaimPort,
    OrgRegistryClaimResult,
    OrgRegistryConflict,
    OrgRegistryError,
    OrgRegistryInvalidRequest,
    OrgRegistryNotLoggedIn,
    OrgRegistryPrincipalMismatch,
    OrgRegistryRateLimited,
    OrgRegistryRecord,
    OrgRegistryType,
    OrgRegistryUnauthorized,
    OrgRegistryUnavailable,
    OrgRegistryWireContract,
    bind_default_claim,
    bind_group_claim,
    is_canonical_uuid4,
)
from .pairing.records import DevicePairing, DevicePairingPins

_MAX_ID_LEN = 512
_MAX_JWT_LEN = 16384
_MAX_CIPHERTEXT_LEN = 65536
_DECISIONS = frozenset({"approved", "rejected"})


def _require_non_empty_text(name: str, value: object, *, max_len: int) -> str:
    if not isinstance(value, str) or not value.strip() or value.strip() != value:
        raise ValueError(f"{name} must be a non-empty trimmed string")
    if len(value) > max_len:
        raise ValueError(f"{name} exceeds the allowed length")
    if any(ord(ch) < 0x20 for ch in value):
        raise ValueError(f"{name} must not contain control characters")
    return value


def _optional_trimmed_text(name: str, value: object, *, max_len: int) -> str | None:
    if value is None:
        return None
    return _require_non_empty_text(name, value, max_len=max_len)


def _optional_positive_int(name: str, value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _optional_non_negative_int(name: str, value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


_REMOTE_WIRE_ERRORS = frozenset(
    {
        "invalid_request",
        "invalid_token",
        "token_client_not_allowed",
        "invalid_capability",
        "mailbox_not_found",
        "request_not_found",
        "request_not_pending",
        "mailbox_limit_reached",
        "mailbox_closed",
        "request_expired",
        "rate_limited",
        "mailbox_full",
    }
)


class MailboxError(Exception):
    """Base closed-vocabulary failure for org-request mailbox operations.

    Only ``code``, a closed ``detail`` label, and an allowlisted wire
    ``remote_error`` are kept; raw tokens, capabilities, JWTs, ciphertexts,
    and arbitrary upstream response bodies never appear.

    ``step`` (2026-12-10) names the issuer request that failed: ``discovery``,
    ``token`` or ``mailbox``.  It is set where the request is made and is None
    when no single request caused the error, so a caller can report which
    step ran out without guessing from the detail.
    """

    code: str = "MAILBOX_ERROR"
    step: str | None = None

    def __init__(self, detail: str, *, remote_error: str | None = None) -> None:
        cleaned = _require_non_empty_text("detail", detail, max_len=128)
        self.detail = cleaned
        self.remote_error = (
            remote_error
            if isinstance(remote_error, str) and remote_error in _REMOTE_WIRE_ERRORS
            else None
        )
        super().__init__(f"{self.code}: {cleaned}")

    def __repr__(self) -> str:
        return f"{type(self).__name__}(detail={self.detail!r})"

    def at(self, step: str | None) -> "MailboxError":
        """Return this error with ``step`` recorded, for the caller that made the request."""

        self.step = step
        return self


class MailboxNotLoggedIn(MailboxError):
    """Local credential is missing, unreadable, or requires re-authentication."""

    code = "NOT_LOGGED_IN"


class MailboxPrincipalMismatch(MailboxError):
    """Bound issuer, home account, uid, or identity generation changed or differs."""

    code = "PRINCIPAL_MISMATCH"


class MailboxCapabilityMissing(MailboxError):
    """Authority-private mailbox capability is missing, unreadable, or unbound."""

    code = "MAILBOX_CAPABILITY_MISSING"


class MailboxUnauthorized(MailboxError):
    """Mailbox endpoint refused authentication or authorization (401/403)."""

    code = "MAILBOX_UNAUTHORIZED"


class MailboxClosedError(MailboxError):
    """Mailbox is closed or request expired and no longer accepts replies (410)."""

    code = ipc_errors.ORG_REQUESTS_CLOSED

    def __init__(
        self,
        detail: str = "mailbox-closed",
        *,
        status_code: int | None = None,
        remote_error: str | None = None,
    ) -> None:
        self.status_code = status_code if type(status_code) is int else None
        super().__init__(detail, remote_error=remote_error)


class MailboxNotFound(MailboxError):
    """Mailbox or associated request was not found (404)."""

    code = "MAILBOX_NOT_FOUND"


_REMOTE_REQUEST_STATUSES = frozenset(
    {"pending", "replied", "completed", "refused", "expired", "closed"}
)


class MailboxConflict(MailboxError):
    """Mailbox state conflict, such as a duplicate or non-pending reply (409)."""

    code = "MAILBOX_CONFLICT"

    def __init__(
        self,
        detail: str = "state-conflict",
        *,
        remote_status: str | None = None,
        status_code: int | None = None,
        remote_error: str | None = None,
    ) -> None:
        self.remote_status = (
            remote_status
            if isinstance(remote_status, str) and remote_status in _REMOTE_REQUEST_STATUSES
            else None
        )
        self.status_code = status_code if type(status_code) is int else None
        super().__init__(detail, remote_error=remote_error)


class MailboxRateLimited(MailboxError):
    """Mailbox endpoint rate-limited the caller (429)."""

    code = ipc_errors.RATE_LIMITED

    def __init__(
        self,
        detail: str = "rate-limited",
        *,
        retry_after_ms: int | None = None,
        remote_error: str | None = None,
    ) -> None:
        self.retry_after_ms = (
            retry_after_ms if type(retry_after_ms) is int and retry_after_ms >= 0 else None
        )
        super().__init__(detail, remote_error=remote_error)


class MailboxUnavailable(MailboxError):
    """Transport, redirect, lock, timeout, protocol, or 5xx failure."""

    code = "MAILBOX_UNAVAILABLE"

    def __init__(
        self,
        detail: str,
        *,
        remote_error: str | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(detail, remote_error=remote_error)
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class MailboxPrincipal:
    """Bound deployment/home identity resolved by the composition root.

    Binds ``issuer``, stable OIDC ``uid`` (``sub``), committed ``owner``
    (``preferred_username``, never assumed literally equal to ``uid``), and
    optional ``generation``.
    """

    issuer: str
    uid: str
    owner: str
    generation: int | None = None

    def __post_init__(self) -> None:
        _require_non_empty_text("issuer", self.issuer, max_len=2048)
        _require_non_empty_text("uid", self.uid, max_len=_MAX_ID_LEN)
        _require_non_empty_text("owner", self.owner, max_len=_MAX_ID_LEN)
        _optional_positive_int("generation", self.generation)


MailboxPurpose = Literal["invite", "public"]
INVITE_MAILBOX_PREFIX = "invite:"


def mailbox_purpose(org_id: str) -> MailboxPurpose:
    """The purpose declared to the issuer, derived from the local mailbox id."""

    return "invite" if org_id.startswith(INVITE_MAILBOX_PREFIX) else "public"


@dataclass(frozen=True, slots=True)
class LocalMailbox:
    """One mailbox whose capability this home still holds; the capability is never included."""

    org_id: str
    mailbox_id: str
    created_at_ms: int


@dataclass(frozen=True, slots=True)
class MailboxCreated:
    """Public metadata returned after creating or recovering a mailbox; holds no capability."""

    mailbox_id: str
    issuer: str
    created_at_ms: int | None = None
    expires_at_ms: int | None = None

    def __post_init__(self) -> None:
        _require_non_empty_text("mailbox_id", self.mailbox_id, max_len=_MAX_ID_LEN)
        _require_non_empty_text("issuer", self.issuer, max_len=2048)
        _optional_positive_int("created_at_ms", self.created_at_ms)
        _optional_positive_int("expires_at_ms", self.expires_at_ms)


@dataclass(frozen=True, slots=True)
class MailboxRequestReceipt:
    """Public receipt for one submitted mailbox request."""

    mailbox_id: str
    request_id: str
    status: str
    expires_at_ms: int | None = None
    created_at_ms: int | None = None

    def __post_init__(self) -> None:
        _require_non_empty_text("mailbox_id", self.mailbox_id, max_len=_MAX_ID_LEN)
        _require_non_empty_text("request_id", self.request_id, max_len=_MAX_ID_LEN)
        _require_non_empty_text("status", self.status, max_len=64)
        _optional_positive_int("expires_at_ms", self.expires_at_ms)
        _optional_positive_int("created_at_ms", self.created_at_ms)


@dataclass(frozen=True, slots=True)
class MailboxRequestView:
    """Requester-side read view bound to one ``(mailbox_id, request_id)`` pair."""

    mailbox_id: str
    request_id: str
    status: str
    decision: str | None = None
    reply_ciphertext: str | None = field(default=None, repr=False)
    error_code: str | None = None
    retry_after_ms: int | None = None
    expires_at_ms: int | None = None
    created_at_ms: int | None = None
    replied_at_ms: int | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty_text("mailbox_id", self.mailbox_id, max_len=_MAX_ID_LEN)
        _require_non_empty_text("request_id", self.request_id, max_len=_MAX_ID_LEN)
        _require_non_empty_text("status", self.status, max_len=64)
        if self.decision is not None and self.decision not in _DECISIONS:
            raise ValueError("decision must be 'approved' or 'rejected'")
        _optional_trimmed_text(
            "reply_ciphertext", self.reply_ciphertext, max_len=_MAX_CIPHERTEXT_LEN
        )
        _optional_trimmed_text("error_code", self.error_code, max_len=128)
        _optional_trimmed_text("reason", self.reason, max_len=128)
        _optional_non_negative_int("retry_after_ms", self.retry_after_ms)
        _optional_positive_int("expires_at_ms", self.expires_at_ms)
        _optional_positive_int("created_at_ms", self.created_at_ms)
        _optional_positive_int("replied_at_ms", self.replied_at_ms)


@dataclass(frozen=True, slots=True)
class MailboxRequestItem:
    """One requester entry observed by the authority during ``list_requests``."""

    mailbox_id: str
    request_id: str
    status: str
    request_jwt: str | None = field(default=None, repr=False)
    created_at_ms: int | None = None
    expires_at_ms: int | None = None
    uid: str | None = None
    device_public_key: str | None = None
    nonce: str | None = None
    replied_at_ms: int | None = None

    def __post_init__(self) -> None:
        _require_non_empty_text("mailbox_id", self.mailbox_id, max_len=_MAX_ID_LEN)
        _require_non_empty_text("request_id", self.request_id, max_len=_MAX_ID_LEN)
        _require_non_empty_text("status", self.status, max_len=64)
        _optional_trimmed_text("request_jwt", self.request_jwt, max_len=_MAX_JWT_LEN)
        _optional_positive_int("created_at_ms", self.created_at_ms)
        _optional_positive_int("expires_at_ms", self.expires_at_ms)
        _optional_trimmed_text("uid", self.uid, max_len=_MAX_ID_LEN)
        _optional_trimmed_text("device_public_key", self.device_public_key, max_len=4096)
        _optional_trimmed_text("nonce", self.nonce, max_len=_MAX_ID_LEN)
        _optional_positive_int("replied_at_ms", self.replied_at_ms)


@dataclass(frozen=True, slots=True)
class MailboxRequestPage:
    """One authority-side listing page for a single mailbox."""

    mailbox_id: str
    items: tuple[MailboxRequestItem, ...]
    next_cursor: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty_text("mailbox_id", self.mailbox_id, max_len=_MAX_ID_LEN)
        _optional_trimmed_text("next_cursor", self.next_cursor, max_len=_MAX_ID_LEN)


@dataclass(frozen=True, slots=True)
class MailboxReplyReceipt:
    """Public confirmation that an authority reply was recorded."""

    mailbox_id: str
    request_id: str
    status: str
    replied_at_ms: int | None = None

    def __post_init__(self) -> None:
        _require_non_empty_text("mailbox_id", self.mailbox_id, max_len=_MAX_ID_LEN)
        _require_non_empty_text("request_id", self.request_id, max_len=_MAX_ID_LEN)
        _require_non_empty_text("status", self.status, max_len=64)
        _optional_positive_int("replied_at_ms", self.replied_at_ms)


@dataclass(frozen=True, slots=True)
class MailboxClosed:
    """Public confirmation that a mailbox was closed."""

    mailbox_id: str
    closed: bool = True

    def __post_init__(self) -> None:
        _require_non_empty_text("mailbox_id", self.mailbox_id, max_len=_MAX_ID_LEN)


@dataclass(frozen=True, slots=True)
class MailboxHttpRequest:
    """Contract-produced HTTP request shape executed by the credential transport."""

    method: Literal["GET", "POST", "PUT", "DELETE"]
    path: str
    query: tuple[tuple[str, str], ...] = ()
    json_body: Mapping[str, Any] | None = field(default=None, repr=False)
    extra_headers: tuple[tuple[str, str], ...] = ()


class MailboxWireContract(Protocol):
    """Injectable wire contract supplying BetterAuth HTTP routes, headers, and claims."""

    def build_create_mailbox(self, purpose: MailboxPurpose) -> MailboxHttpRequest: ...

    def parse_create_mailbox(
        self, issuer: str, status: int, payload: Any
    ) -> tuple[MailboxCreated, str]: ...

    def build_post_request(
        self, mailbox_id: str, *, device_public_key: str, nonce: str
    ) -> MailboxHttpRequest: ...

    def parse_post_request(
        self, mailbox_id: str, status: int, payload: Any
    ) -> MailboxRequestReceipt: ...

    def build_read_request(
        self, mailbox_id: str, request_id: str
    ) -> MailboxHttpRequest: ...

    def parse_read_request(
        self, mailbox_id: str, request_id: str, status: int, payload: Any
    ) -> MailboxRequestView: ...

    def build_list_requests(
        self,
        mailbox_id: str,
        *,
        status: str = "pending",
        cursor: str | None = None,
        limit: int | None = None,
    ) -> MailboxHttpRequest: ...

    def parse_list_requests(
        self, mailbox_id: str, status: int, payload: Any
    ) -> MailboxRequestPage: ...

    def build_reply_request(
        self,
        mailbox_id: str,
        request_id: str,
        *,
        decision: str,
        reply_ciphertext: str | None,
        error_code: str | None,
        retry_after_ms: int | None,
    ) -> MailboxHttpRequest: ...

    def parse_reply_request(
        self, mailbox_id: str, request_id: str, status: int, payload: Any
    ) -> MailboxReplyReceipt: ...

    def build_close_mailbox(self, mailbox_id: str) -> MailboxHttpRequest: ...

    def parse_close_mailbox(
        self, mailbox_id: str, status: int, payload: Any
    ) -> MailboxClosed: ...

    def authority_auth_header(self, capability: str) -> tuple[str, str]: ...

    def verify_access_token_claims(
        self,
        access_token: str,
        *,
        expected_issuer: str,
        expected_uid: str,
        expected_owner: str,
    ) -> None: ...


class OrgRequestMailboxPort(Protocol):
    """Resident-facing secret-free mailbox port; URL, transport, and credentials stay bound inside."""

    def create_mailbox(
        self, org_id: str, *, timeout: float | None = None
    ) -> MailboxCreated: ...

    def lookup_mailbox_for_org(self, org_id: str) -> MailboxCreated | None: ...

    def local_mailboxes(self) -> tuple[LocalMailbox, ...]: ...

    def holds_mailbox(self, mailbox_id: str) -> bool: ...

    def post_request(
        self,
        mailbox_id: str,
        *,
        device_public_key: str,
        nonce: str,
        timeout: float | None = None,
    ) -> MailboxRequestReceipt: ...

    def read_request(
        self, mailbox_id: str, request_id: str, *, timeout: float | None = None
    ) -> MailboxRequestView: ...

    def list_requests(
        self,
        mailbox_id: str,
        *,
        status: str = "pending",
        cursor: str | None = None,
        limit: int | None = None,
        timeout: float | None = None,
    ) -> MailboxRequestPage: ...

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
    ) -> MailboxReplyReceipt: ...

    def close_mailbox(
        self,
        mailbox_id: str,
        *,
        timeout: float | None = None,
        forget_capability: bool = True,
    ) -> MailboxClosed: ...

    def forget_mailbox_capability(self, mailbox_id: str) -> bool: ...


__all__ = [
    "DeviceEvent",
    "DevicePairing",
    "DevicePairingPins",
    "DeviceReceiver",
    "DeviceRegistry",
    "HandoffJournal",
    "INVITE_MAILBOX_PREFIX",
    "LocalMailbox",
    "MailboxCapabilityMissing",
    "MailboxClosed",
    "MailboxClosedError",
    "MailboxConflict",
    "MailboxCreated",
    "MailboxError",
    "MailboxHttpRequest",
    "MailboxNotFound",
    "MailboxNotLoggedIn",
    "MailboxPrincipal",
    "MailboxPrincipalMismatch",
    "MailboxPurpose",
    "MailboxRateLimited",
    "MailboxReplyReceipt",
    "MailboxRequestItem",
    "MailboxRequestPage",
    "MailboxRequestReceipt",
    "MailboxRequestView",
    "MailboxUnauthorized",
    "MailboxUnavailable",
    "MailboxWireContract",
    "OIDC_IDENTITY_MODE",
    "OrgRegistryClaimOutcome",
    "OrgRegistryClaimPort",
    "OrgRegistryClaimResult",
    "OrgRegistryConflict",
    "OrgRegistryError",
    "OrgRegistryInvalidRequest",
    "OrgRegistryNotLoggedIn",
    "OrgRegistryPrincipalMismatch",
    "OrgRegistryRateLimited",
    "OrgRegistryRecord",
    "OrgRegistryType",
    "OrgRegistryUnauthorized",
    "OrgRegistryUnavailable",
    "OrgRegistryWireContract",
    "OrgRequestMailboxPort",
    "OutboundAttempts",
    "OwnerDeviceApprovals",
    "OwnerDeviceRecords",
    "ReceivingDevice",
    "bind_default_claim",
    "bind_group_claim",
    "delivery_digest",
    "is_canonical_uuid4",
    "is_user_home",
    "operation_identity",
    "sign_device_proof",
    "user_identity_error",
    "validate_user_cell",
    "validate_user_document",
    "verify_device_proof",
]
