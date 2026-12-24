# Decision record (P2 BetterAuth mailbox authority ports, 2026-12-09):
# - BetterAuth stores no org name or network info: ``create_mailbox(org_id)``
#   uses ``org_id`` (the org spaceId) strictly for local 0600 capability
#   binding inside the credentials-side port and never POSTs org names or
#   authorityServerPublic.
# - Plaintext mailbox capabilities stay exclusively inside the credentials-side
#   ``OrgRequestMailboxPort``; resident DTOs never hold or pass capabilities.
# - Verified JWT claims match the HTTP contract strictly:
#   ``iss``, ``requestId``, ``mailboxId``, ``sub``, ``preferred_username``,
#   ``devicePublicKey``, ``iat``, ``exp``.  ``preferred_username`` is the P1
#   membership owner (target/parent precheck & boundOwner), while ``sub`` is
#   the verified uid for durable records, deduplication, and sealed reply
#   binding (``devicePublicKey`` is both bound handshake key and seal key).
# - Requests may remain offline for 24h; no synthetic 5-minute max age is
#   applied.  Signature ``iat``/``exp`` and mailbox item ``expires_at_ms`` are
#   checked distinctly.
"""Whitelist DTOs and injected ports for BetterAuth org-join mailboxes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from mobe.core.domain.cells.kinds.user.interface import MailboxCapabilityMissing
from mobe.identity import MailboxError

from .store import MailboxStoreError

DEFAULT_MAX_APPROVALS_PER_24H = 50
DEFAULT_CLOCK_SKEW_MS = 30_000


class MailboxRequestInvalid(Exception):
    """Terminal validation or signature refusal for one mailbox request."""

    def __init__(self, code: str, label: str = "invalid-request") -> None:
        super().__init__(label)
        self.code = code
        self.label = label


class MailboxVerifierUnavailable(Exception):
    """Transient JWKS or issuer failure; caller must fail closed and retry."""

    def __init__(self, label: str = "issuer-unavailable") -> None:
        super().__init__(label)
        self.label = label


class MailboxCapacityReached(Exception):
    """The account cannot open another mailbox until capacity is available."""


class MailboxCreationThrottled(Exception):
    """A definite creation refusal with a wait before another user attempt."""

    def __init__(self, retry_after_ms: int) -> None:
        super().__init__("mailbox creation throttled")
        self.retry_after_ms = retry_after_ms


class MailboxReplyTerminal(Exception):
    """Terminal HTTP v1 reply rejection (409 request_not_pending / 410 expired or closed)."""

    def __init__(self, code: str, *, status: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


LOGIN_BUSY = "login-busy"
_ISSUER_STEPS = frozenset({"discovery", "token", "mailbox"})
_LOCAL_DETAILS = frozenset({"credential-io", "identity-busy"})
_ISSUER_REASONS = {
    "timeout": "timeout",
    **dict.fromkeys(
        ("issuer-unreachable", "network-unreachable", "refresh-unanswered", "refresh-incomplete", "server-error"),
        "unreachable",
    ),
    **dict.fromkeys(
        ("http-malformed", "issuer-answer-malformed", "mailbox-mismatch", "response-invalid", "response-too-large"),
        "invalid-response",
    ),
}


def login_busy_text(error: object) -> str | None:
    """What to tell the user when the sign-in service was busy: the login is intact, a later call works."""

    return "登录服务繁忙，请稍后再试" if getattr(error, "detail", None) == LOGIN_BUSY else None


def mailbox_failure_cause(error: Exception) -> tuple[str, str]:
    """The declared ``(phase, reason)`` of a failure; text outside the vocabulary never passes."""

    if isinstance(error, (MailboxStoreError, MailboxCapabilityMissing)):
        return "local-state", "unavailable"
    if not isinstance(error, MailboxError):
        return "daemon", "unexpected"
    if error.detail in _LOCAL_DETAILS:
        return "local-state", "unavailable"
    phase = error.step if error.step in _ISSUER_STEPS else "mailbox"
    return phase, _ISSUER_REASONS.get(error.detail, "refused")


@dataclass(frozen=True, slots=True)
class MailboxCreated:
    """Public metadata returned by ``create_mailbox`` / ``lookup_mailbox_for_org`` (no capability)."""

    mailbox_id: str
    issuer: str
    created_at_ms: int | None = None
    expires_at_ms: int | None = None


@dataclass(frozen=True, slots=True)
class MailboxClosed:
    """Result of ``close_mailbox``."""

    mailbox_id: str
    closed: bool


@dataclass(frozen=True, slots=True)
class MailboxRequestItem:
    """One request item returned by ``list_requests`` (HTTP v1 §3.4)."""

    mailbox_id: str
    request_id: str
    status: str
    request_jwt: str | None = None
    created_at_ms: int | None = None
    expires_at_ms: int | None = None
    uid: str | None = None
    device_public_key: str | None = None
    nonce: str | None = None
    replied_at_ms: int | None = None


@dataclass(frozen=True, slots=True)
class MailboxRequestPage:
    """One page of mailbox requests plus optional continuation cursor."""

    items: tuple[MailboxRequestItem, ...]
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class MailboxReplyReceipt:
    """Acknowledgement returned by ``reply_request`` (HTTP v1 §3.5)."""

    mailbox_id: str
    request_id: str
    status: str
    replied_at_ms: int | None = None


@dataclass(frozen=True, slots=True)
class MailboxRequestReceipt:
    """Acknowledgement returned to an applicant by ``post_request`` (HTTP v1 §3.3)."""

    mailbox_id: str
    request_id: str
    status: str
    expires_at_ms: int | None = None
    created_at_ms: int | None = None


@dataclass(frozen=True, slots=True)
class MailboxRequestView:
    """Applicant poll view returned by ``read_request`` (HTTP v1 §3.6)."""

    mailbox_id: str
    request_id: str
    status: str
    decision: str | None = None
    reply_ciphertext: str | None = None
    error_code: str | None = None
    retry_after_ms: int | None = None
    expires_at_ms: int | None = None
    created_at_ms: int | None = None
    replied_at_ms: int | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class VerifiedMailboxRequest:
    """JWT claims verified against the deployed issuer's JWKS (HTTP v1.1 §8)."""

    request_id: str
    mailbox_id: str
    issuer: str
    sub: str
    preferred_username: str
    device_public_key: str
    iat_ms: int
    exp_ms: int
    nonce: str | None = None
    jti: str | None = None


@dataclass(frozen=True, slots=True)
class IssuedCredentialReply:
    """Sealed credential reply bound to ``(sub, devicePublicKey)`` with explicit expiry."""

    reply_ciphertext: str
    expires_at_ms: int


class LocalMailbox(Protocol):
    @property
    def org_id(self) -> str: ...

    @property
    def mailbox_id(self) -> str: ...

    @property
    def created_at_ms(self) -> int: ...


class OrgRequestMailboxPort(Protocol):
    def create_mailbox(
        self, org_id: str, *, timeout: float | None = None
    ) -> MailboxCreated:
        """Raise MailboxCapacityReached or MailboxCreationThrottled on a definite quota refusal."""
        ...

    def lookup_mailbox_for_org(self, org_id: str) -> MailboxCreated | None: ...

    def local_mailboxes(self) -> tuple[LocalMailbox, ...]:
        """Every mailbox this home can still operate."""
        ...

    def forget_mailbox_capability(self, mailbox_id: str) -> bool: ...

    def list_requests(
        self,
        mailbox_id: str,
        *,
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
        error_code: str | None = None,
        retry_after_ms: int | None = None,
        timeout: float | None = None,
    ) -> MailboxReplyReceipt: ...

    def close_mailbox(
        self, mailbox_id: str, *, timeout: float | None = None
    ) -> MailboxClosed: ...


class RequestVerifierPort(Protocol):
    def verify_request(
        self,
        item: MailboxRequestItem,
        *,
        expected_issuer: str,
        expected_mailbox_id: str,
        now_ms: int,
    ) -> VerifiedMailboxRequest: ...


@dataclass(frozen=True, slots=True)
class InvitationProof:
    nonce: str
    expires_at_ms: int

    @property
    def grant_prefix(self) -> str:
        return f"mobe-account-grant:v4:{self.nonce}:"


class CredentialIssuerPort(Protocol):
    def issue_and_encrypt(
        self,
        *,
        operation_id: str,
        org: str,
        space_id: str,
        tailnet_id: str,
        mailbox_id: str,
        verified_sub: str,
        preferred_username: str,
        device_public_key: str,
        request_id: str,
        invitation: InvitationProof | None = None,
    ) -> IssuedCredentialReply: ...


class AdmissionPrecheckPort(Protocol):
    def precheck_admission(
        self,
        *,
        org: str,
        space_id: str,
        tailnet_id: str,
        owner: str,
        verified_sub: str,
    ) -> str: ...


@dataclass(frozen=True, slots=True)
class RequestMailboxPorts:
    """Composition bundle injecting mailbox, verifier, issuer, precheck, and limits."""

    mailbox: OrgRequestMailboxPort
    verifier: RequestVerifierPort
    issuer: CredentialIssuerPort
    precheck: AdmissionPrecheckPort | None = None
    deployed_issuer: Callable[[], str | None] | None = None
    account_generation: Callable[[], object | None] | None = None
    max_approvals_per_24h: int = DEFAULT_MAX_APPROVALS_PER_24H
    clock_skew_ms: int = DEFAULT_CLOCK_SKEW_MS


__all__ = [
    "DEFAULT_CLOCK_SKEW_MS",
    "DEFAULT_MAX_APPROVALS_PER_24H",
    "AdmissionPrecheckPort",
    "CredentialIssuerPort",
    "InvitationProof",
    "IssuedCredentialReply",
    "LocalMailbox",
    "MailboxCapacityReached",
    "MailboxClosed",
    "MailboxCreated",
    "MailboxCreationThrottled",
    "MailboxReplyReceipt",
    "MailboxReplyTerminal",
    "MailboxRequestInvalid",
    "MailboxRequestItem",
    "MailboxRequestPage",
    "MailboxRequestReceipt",
    "MailboxRequestView",
    "MailboxVerifierUnavailable",
    "OrgRequestMailboxPort",
    "RequestMailboxPorts",
    "RequestVerifierPort",
    "VerifiedMailboxRequest",
    "mailbox_failure_cause",
]
