# Decision record (E1 BetterAuth organization registry claim types, 2026-12-14):
# - Defines the secret-free resident port (OrgRegistryClaimPort), closed-
#   vocabulary errors, wire contract protocol, and verified claim result DTOs
#   for POST /api/auth/mobe/org-registry/orgs.
# - Classification ("personal" | "group") lives exclusively at this registry
#   boundary; the org and Tailnet implementation retain ordinary topology.
# - Never exposes tokens, refresh tokens, URLs, transports, or caller-supplied
#   creator identity on the resident port.
"""Secret-free organization registry claim DTOs, errors, and port protocol."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol
import uuid

from mobe.kernel import ipc_errors

OrgRegistryType = Literal["personal", "group"]
OrgRegistryClaimOutcome = Literal["created", "existing", "default_exists"]

_MAX_ID_LEN = 512
_MAX_ADDRESS_LEN = 8192
_VALID_TYPES = frozenset({"personal", "group"})
_VALID_OUTCOMES = frozenset({"created", "existing", "default_exists"})
_ORG_REGISTRY_REMOTE_ERRORS = frozenset(
    {
        "invalid_request",
        "invalid_token",
        "token_client_not_allowed",
        "personal_org_exists",
        "org_id_conflict",
        "org_type_mismatch",
        "org_claim_conflict",
        "org_not_found",
        "rate_limited",
    }
)


def is_canonical_uuid4(value: object) -> bool:
    """Return True only for a canonical lowercase hyphenated UUID4 string."""

    if not isinstance(value, str) or len(value) != 36:
        return False
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return False
    return parsed.version == 4 and str(parsed) == value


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


def _require_positive_int(name: str, value: object) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


class OrgRegistryError(Exception):
    """Base closed-vocabulary, secret-free failure for BetterAuth org-registry calls."""

    code: str = "ORG_REGISTRY_ERROR"
    step: str | None = None

    def __init__(self, detail: str, *, remote_error: str | None = None) -> None:
        cleaned = _require_non_empty_text("detail", detail, max_len=128)
        self.detail = cleaned
        self.remote_error = (
            remote_error
            if isinstance(remote_error, str) and remote_error in _ORG_REGISTRY_REMOTE_ERRORS
            else None
        )
        super().__init__(f"{self.code}: {cleaned}")

    def __repr__(self) -> str:
        return f"{type(self).__name__}(detail={self.detail!r})"

    def at(self, step: str | None) -> OrgRegistryError:
        self.step = step
        return self


class OrgRegistryNotLoggedIn(OrgRegistryError):
    """Local credential is missing, unreadable, or requires re-authentication."""

    code = "NOT_LOGGED_IN"


class OrgRegistryPrincipalMismatch(OrgRegistryError):
    """Bound issuer, home account, uid, or identity generation changed or differs."""

    code = "PRINCIPAL_MISMATCH"


class OrgRegistryUnauthorized(OrgRegistryError):
    """Registry endpoint refused authorization (403)."""

    code = "ORG_REGISTRY_UNAUTHORIZED"


class OrgRegistryInvalidRequest(OrgRegistryError):
    """Registry endpoint refused the request payload (400)."""

    code = "ORG_REGISTRY_INVALID_REQUEST"


class OrgRegistryConflict(OrgRegistryError):
    """Unrelated ID conflict, type mismatch, or claim conflict (409)."""

    code = "ORG_REGISTRY_CONFLICT"

    def __init__(
        self,
        detail: str = "state-conflict",
        *,
        status_code: int | None = None,
        remote_error: str | None = None,
    ) -> None:
        self.status_code = status_code if type(status_code) is int else None
        super().__init__(detail, remote_error=remote_error)


class OrgRegistryRateLimited(OrgRegistryError):
    """Registry endpoint rate-limited the caller (429)."""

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


class OrgRegistryUnavailable(OrgRegistryError):
    """Transport, redirect, lock, timeout, protocol, malformed reply, or 5xx failure."""

    code = "ORG_REGISTRY_UNAVAILABLE"
    reasons = frozenset({
        "creator-mismatch", "credential-io", "http-malformed", "identity-busy",
        "invalid-issuer-url", "invalid-request", "invalid-request-path",
        "issuer-answer-malformed", "issuer-unreachable", "login-busy", "network-unreachable",
        "organization-not-registered", "origin-mismatch", "redirect-refused",
        "refresh-incomplete", "refresh-unanswered", "response-invalid",
        "response-mismatch", "response-too-large", "retry-exhausted",
        "server-error", "timeout", "unexpected-status", "wire-contract-unconfigured",
    })

    def __init__(
        self,
        detail: str,
        *,
        remote_error: str | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(detail, remote_error=remote_error)
        self.status_code = status_code

    def diagnostics(self) -> dict[str, str | int]:
        return self.safe_diagnostics(self.detail, self.status_code)

    @classmethod
    def safe_diagnostics(cls, reason: object, status: object) -> dict[str, str | int]:
        fields: dict[str, str | int] = {}
        if isinstance(reason, str) and reason in cls.reasons:
            fields["registryReason"] = reason
        if type(status) is int and 100 <= status <= 599:
            fields["registryHttpStatus"] = status
        return fields


@dataclass(frozen=True, slots=True)
class OrgRegistryRecord:
    """Verified BetterAuth organization registry row returned by claim endpoints."""

    org_id: str
    org_type: OrgRegistryType
    creator: str | None
    created_at_ms: int
    join_address: str | None = None

    def __post_init__(self) -> None:
        if not is_canonical_uuid4(self.org_id):
            raise ValueError("org_id must be a canonical lowercase UUID4")
        if self.org_type not in _VALID_TYPES:
            raise ValueError("org_type must be 'personal' or 'group'")
        _optional_trimmed_text("creator", self.creator, max_len=_MAX_ID_LEN)
        _require_positive_int("created_at_ms", self.created_at_ms)
        _optional_trimmed_text("join_address", self.join_address, max_len=_MAX_ADDRESS_LEN)

    @property
    def is_default_for_creator(self) -> bool:
        """Whether the row is the current account's default registration."""
        return self.org_type == "personal" and self.creator is not None


@dataclass(frozen=True, slots=True)
class OrgRegistryClaimResult:
    """Verified outcome of POST /api/auth/mobe/org-registry/orgs."""

    outcome: OrgRegistryClaimOutcome
    org: OrgRegistryRecord

    def __post_init__(self) -> None:
        if self.outcome not in _VALID_OUTCOMES:
            raise ValueError("outcome must be 'created', 'existing', or 'default_exists'")


class OrgRegistryWireContract(Protocol):
    """Injectable wire contract for BetterAuth org-registry claim requests."""

    def build_claim_org(self, org_id: str, org_type: OrgRegistryType) -> Any: ...

    def parse_claim_org(
        self,
        *,
        requested_id: str,
        requested_type: OrgRegistryType,
        expected_creator_uid: str,
        status: int,
        payload: Any,
    ) -> OrgRegistryClaimResult: ...

    def verify_access_token_claims(
        self,
        access_token: str,
        *,
        expected_issuer: str,
        expected_uid: str,
        expected_owner: str,
    ) -> None: ...


class OrgRegistryClaimPort(Protocol):
    """Resident-facing secret-free port for claiming an organization UUID."""

    def claim_org(
        self,
        org_id: str,
        *,
        org_type: OrgRegistryType = "group",
        timeout: float | None = None,
    ) -> OrgRegistryClaimResult: ...


def bind_group_claim(
    port: OrgRegistryClaimPort, *, timeout: float | None = None
) -> Callable[[str], OrgRegistryClaimResult]:
    """Bind an ordinary group-claim call with classification checks at the registry boundary."""

    def _claim(org_id: str) -> OrgRegistryClaimResult:
        result = port.claim_org(org_id, org_type="group", timeout=timeout)
        if not isinstance(result, OrgRegistryClaimResult):
            raise OrgRegistryUnavailable("response-invalid")
        if result.outcome == "default_exists" or result.org.org_type != "group":
            raise OrgRegistryUnavailable("response-invalid")
        return result

    return _claim


def bind_default_claim(
    port: OrgRegistryClaimPort, *, timeout: float | None = None
) -> Callable[[str], OrgRegistryClaimResult]:
    """Bind a default-org claim call with classification checks at the registry boundary."""

    def _claim(org_id: str) -> OrgRegistryClaimResult:
        result = port.claim_org(org_id, org_type="personal", timeout=timeout)
        if not isinstance(result, OrgRegistryClaimResult):
            raise OrgRegistryUnavailable("response-invalid")
        if result.org.org_type != "personal":
            raise OrgRegistryUnavailable("response-invalid")
        return result

    return _claim


__all__ = [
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
    "bind_default_claim",
    "bind_group_claim",
    "is_canonical_uuid4",
]
