"""Harness turn result values and vendor failure classification.

Decision notes:
- ``PROVIDER_RATE_LIMITED`` is permanent for THIS delivery (one attempt, one
  notice, no redelivery) per §8.2 because a 429/rate-limit stops the current
  turn for good and the runtime refused to repeat the model-vendor call, so the
  daemon must agree. Unlike ``PROVIDER_USAGE_LIMIT``, it is deliberately NOT a
  blocking reason: the rate-limit window resets on its own, so no block reason
  maps it, the quota watchdog ignores it, and the agent keeps receiving its
  next message.
- Context-window exhaustion (2026-10-17 runtime incident): when the model
  vendor refuses a request because the conversation exceeded the model window
  (often wrapped in ``invalid_request_error``), wordings that name the limit
  itself map to ``ipc_errors.CONTEXT_EXHAUSTED`` rather than
  ``PROVIDER_INVALID_REQUEST`` so operators distinguish window overflow from
  malformed requests. A bare ``"context length"`` keeps its historical
  invalid-request mapping; both codes are permanent.
- Authentication failures: Claude's 2026-09-17 wording
  ``"Failed to authenticate. API Error: 403 Request not allowed"`` is matched
  on the leading phrase because a bare ``"403"`` or ``"not allowed"`` is too
  generic to substring-match. OAuth/token-refresh/expired-token errors are
  already terminal for the turn runtime, so the daemon agrees rather than
  redelivering.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from mobe.kernel import ipc_errors


class HarnessResultStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


_PERMANENT_FAILURE_CODES = frozenset(
    {
        "PROVIDER_RATE_LIMITED",
        "PROVIDER_USAGE_LIMIT",
        "PROVIDER_AUTHENTICATION_FAILED",
        "PROVIDER_BILLING_ERROR",
        "PROVIDER_PERMISSION_DENIED",
        "PROVIDER_INVALID_REQUEST",
        ipc_errors.CONTEXT_EXHAUSTED,
    }
)


def classify_harness_failure(error: str | None) -> str:
    """Map model-vendor prose to a stable code without persisting secret text."""

    detail = (error or "").casefold()
    if any(
        token in detail
        for token in (
            "context exhausted",
            "prompt is too long",
            "maximum context length",
            "context_length_exceeded",
        )
    ):
        return ipc_errors.CONTEXT_EXHAUSTED
    if any(
        token in detail
        for token in (
            "usage limit",
            "usage_limit",
            "quota exceeded",
            "quota exhausted",
            "insufficient_quota",
            "exceeded your current quota",
        )
    ):
        return "PROVIDER_USAGE_LIMIT"
    if any(
        token in detail
        for token in (
            "429",
            "too many requests",
            "rate limit",
            "rate_limit",
            "resource_exhausted",
        )
    ):
        return "PROVIDER_RATE_LIMITED"
    if any(
        token in detail
        for token in (
            "authentication failed",
            "failed to authenticate",
            "unauthorized",
            "invalid api key",
            "invalid_api_key",
            "oauth_org_not_allowed",
            "oauth",
            "token refresh",
            "expired token",
        )
    ):
        return "PROVIDER_AUTHENTICATION_FAILED"
    if any(
        token in detail
        for token in ("billing error", "billing_error", "payment required")
    ):
        return "PROVIDER_BILLING_ERROR"
    if any(token in detail for token in ("permission denied", "forbidden")):
        return "PROVIDER_PERMISSION_DENIED"
    if any(
        token in detail
        for token in ("invalid request", "invalid_request", "context length")
    ):
        return "PROVIDER_INVALID_REQUEST"
    if any(
        token in detail
        for token in (
            "overloaded",
            "timeout",
            "connection",
        )
    ):
        return "PROVIDER_TRANSIENT_FAILURE"
    return "HARNESS_TRANSIENT_FAILURE"


def harness_failure_code_error(failure_code: object) -> str | None:
    if not isinstance(failure_code, str) or not failure_code or len(failure_code) > 200:
        return "failure_code must be a bounded non-empty string"
    try:
        failure_code.encode("utf-8")
    except UnicodeEncodeError:
        return "failure_code must be valid UTF-8"
    return None


def harness_failure_is_permanent(code: str) -> bool:
    return code in _PERMANENT_FAILURE_CODES


@dataclass(frozen=True, slots=True)
class HarnessResult:
    """A harness turn outcome with a stable failure classification.

    ``message_ids`` lists the ordered inbox members represented by one managed
    batch turn. The turn has no separate identity, so ``delivery_id`` is one of
    those member IDs.
    """

    delivery_id: str
    recipient: str
    status: HarnessResultStatus
    output: str = ""
    error: str | None = None
    failure_code: str | None = None
    message_ids: tuple[str, ...] = ()
    route_label: str | None = None
    route_outcome: str = "done"

    def __post_init__(self) -> None:
        if self.message_ids and self.delivery_id not in self.message_ids:
            raise ValueError("a batch result id must be one of its member message ids")
        if self.route_outcome not in {"done", "next", "refused"}:
            raise ValueError("route_outcome must be done, next, or refused")
        if self.route_outcome == "next":
            if (
                not isinstance(self.route_label, str)
                or not self.route_label
                or not self.route_label.strip()
            ):
                raise ValueError(
                    "route_label must be a non-empty string when route_outcome is next"
                )
        elif self.route_label is not None:
            raise ValueError("route_label is only allowed when route_outcome is next")


__all__ = [
    "HarnessResult",
    "HarnessResultStatus",
    "classify_harness_failure",
    "harness_failure_is_permanent",
]
