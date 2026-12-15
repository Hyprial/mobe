# Decision record (first-login auth failure codes, 2026-12-11):
# - Pre-commit OIDC / identity validation failures (``USER_ID_INVALID``,
#   ``USERNAME_MISSING``, ``USER_ID_MISSING``, ``USERINFO_UNAVAILABLE``,
#   ``USERINFO_INVALID``, ``TOKEN_RESPONSE_INVALID``, ``TOKEN_ENDPOINT_ERROR``,
#   ``ISSUER_UNREACHABLE``, ``OWNER_INVALID``, ``PERMIT_EXPIRED``) all happen
#   before ``commit_identity`` writes credentials or settings, so
#   ``classify_auth_failure`` maps them to terminal state ``failed`` with an
#   ``OperationError`` carrying the code and a fixed authored message from
#   ``AUTH_FAILURE_MESSAGES``.  Raw ``state.error_message`` and ``state.receipt``
#   claims/issuer values are never copied.
# - Unrecognised worker failures keep mapping to ``("unknown", None)`` so
#   ambiguous or partial-commit outcomes remain fail-closed; ``poll_authentication``
#   still downgrades any non-unknown outcome to ``unknown`` if the identity
#   snapshot changed or a commit receipt flag is set.
"""Reconcile worker commits with public identity before same-process promotion.

These checks run inside the admission's continuous lock lifetime. A verified
result is local state, never a wire credential or a replacement for operation
ownership/receipt checks. No credential file or worker implementation is read.
"""

from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

from mobe.core.edge.api.request_catalog.onboarding import (
    CallContext,
    FirstRunSnapshot,
    OperationError,
)
from mobe.identity import (
    OIDC_IDENTITY_MODE,
    DIFFERENT_ACCOUNT_REASON,
    HOME_ACCOUNT_MIGRATION_GUIDE,
    HomeBinding,
    IdentityError,
    IdentityPublicState,
    IdentityRecordError,
    IdentitySnapshot,
    LEGACY_UNBOUND_REASON,
    home_account_conflict_message,
    legacy_business_data_present,
    read_home_binding,
    read_identity_snapshot,
    read_onboarding_identity,
    read_settings_username,
)
from mobe.kernel import ipc_errors

from ..first_run import first_run_status
from ..locks import require_unoverridden_owner
from ..operations import OperationService
from .admission import BootstrapAdmission


def prepare_permit_binding(home: Path) -> tuple[HomeBinding | None, bool]:
    """Read home binding and stat-only legacy state before writing any auth receipt."""

    resolved_home = Path(home)
    return read_home_binding(resolved_home), legacy_business_data_present(resolved_home)


AUTH_FAILURE_MESSAGES = MappingProxyType(
    {
        "USER_ID_INVALID": (
            "OIDC issuer returned an unrecognised user id; nothing was written"
        ),
        "USERNAME_MISSING": (
            "OIDC userinfo response did not include preferred_username; nothing was written"
        ),
        "USER_ID_MISSING": (
            "OIDC userinfo response did not include sub; nothing was written"
        ),
        "USERINFO_UNAVAILABLE": (
            "OIDC userinfo endpoint was unavailable; nothing was written"
        ),
        "USERINFO_INVALID": (
            "OIDC userinfo response was invalid; nothing was written"
        ),
        "TOKEN_RESPONSE_INVALID": (
            "OIDC token response was invalid; nothing was written"
        ),
        "TOKEN_ENDPOINT_ERROR": (
            "OIDC token endpoint rejected the request; nothing was written"
        ),
        "ISSUER_UNREACHABLE": (
            "OIDC issuer could not be reached; nothing was written"
        ),
        "OWNER_INVALID": (
            "OIDC userinfo returned an invalid login identity; nothing was written"
        ),
        "PERMIT_EXPIRED": (
            "commit permit expired before the identity commit; nothing was written"
        ),
    }
)


_BEFORE_VERIFICATION = frozenset({
    ipc_errors.IDENTITY_SOURCE_UNAVAILABLE,
    "ISSUER_UNREACHABLE",
    "DISCOVERY_UNAVAILABLE",
    "DISCOVERY_INVALID",
    "ISSUER_MISMATCH",
    "PROFILE_ISSUER_INVALID",
    "ENDPOINT_ORIGIN_MISMATCH",
    "TOKEN_ENDPOINT_ERROR",
    "DEVICE_AUTH_INVALID",
})


def classify_begin_failure(
    admission: BootstrapAdmission, error: BaseException
) -> tuple[str, OperationError | None] | None:
    """Close only a confirmed pre-verification failure in the same identity snapshot."""
    data = getattr(error, "data", None)
    details = data if isinstance(data, dict) else {}
    if (
        getattr(error, "dispatched", False) is True
        or details.get("outcome") not in (None, "not_executed")
        or details.get("dispatched")
        or details.get("owner") is not None
        or details.get("identityCommitted")
        or details.get("credentialCommitted")
        or details.get("settingsCommitted")
    ):
        return "unknown", None
    if not isinstance(error, IdentityError):
        return None
    if error.code not in _BEFORE_VERIFICATION and details.get("outcome") != "not_executed":
        return None
    admission.locks.require_active()
    try:
        observed = read_identity_snapshot(admission.home)
    except (IdentityRecordError, OSError, ValueError):
        return "unknown", None
    if observed != admission.identity.snapshot:
        return "unknown", None
    return "failed", OperationError(
        code=ipc_errors.IDENTITY_SOURCE_UNAVAILABLE,
        message="Could not start device authorization. Check the identity service and retry.",
    )


def classify_auth_failure(state: IdentityPublicState) -> tuple[str, OperationError | None]:
    """Map an identity worker terminal non-commit state into journal outcome + error."""

    if state.state == "failed" and state.error_code == "HOME_ACCOUNT_CONFLICT":
        return "failed", project_home_account_conflict(state)
    if state.state == "failed":
        outcome = {
            "DEVICE_CODE_EXPIRED": "expired",
            "ACCESS_DENIED": "denied",
        }.get(state.error_code)
        if outcome is not None:
            return outcome, None
        code = state.error_code
        message = AUTH_FAILURE_MESSAGES.get(code) if isinstance(code, str) else None
        if code is not None and message is not None:
            return "failed", OperationError(code=code, message=message)
    return "unknown", None


def build_bootstrap_status(
    *,
    home: Path,
    state_dir: Path,
    operations: OperationService,
    context: CallContext,
    verified: "VerifiedIdentity | None",
) -> dict[str, Any]:
    """Project bootstrap onboarding status with verified firstRun and username."""

    try:
        trusted = read_onboarding_identity(home)
    except (IdentityRecordError, OSError, ValueError):
        trusted = None
    if (
        verified is None
        or trusted is None
        or trusted[0] != verified.snapshot
    ):
        first_run = FirstRunSnapshot(
            state="unavailable" if context.owner is not None else "none"
        )
    else:
        first_run = first_run_status(
            home,
            operations.root,
            authenticated=context.owner is not None,
            subject=trusted[2],
        )
    username = read_settings_username(home) if context.owner is not None else None
    result = operations.status(context, first_run=first_run, username=username)
    try:
        current = read_onboarding_identity(home)
    except (IdentityRecordError, OSError, ValueError):
        current = None
    if current != trusted:
        result["firstRun"] = FirstRunSnapshot(state="unavailable").as_status()
    elif verified is not None and current is not None and current[0] == verified.snapshot and context.owner:
        from mobe.core.app.onboarding.lifecycle.user_cell import login_cell_status

        if (status := login_cell_status(home, state_dir, verified.snapshot)) is not None:
            result["userCell"] = status
    return result


def project_home_account_conflict(state: IdentityPublicState) -> OperationError:
    """Project an internal ``HOME_ACCOUNT_CONFLICT`` failure into ``IDENTITY_CONFLICT``."""

    receipt = state.receipt
    reason_raw = receipt.get("reason")
    reason = (
        reason_raw
        if isinstance(reason_raw, str)
        and reason_raw in {DIFFERENT_ACCOUNT_REASON, LEGACY_UNBOUND_REASON}
        else DIFFERENT_ACCOUNT_REASON
    )
    guide_raw = receipt.get("guide")
    guide = (
        guide_raw
        if isinstance(guide_raw, str) and guide_raw.strip()
        else HOME_ACCOUNT_MIGRATION_GUIDE
    )
    login_user_id = receipt.get("loginUserId")
    issuer = receipt.get("issuer")
    data: dict[str, str] | None = None
    if (
        isinstance(login_user_id, str)
        and login_user_id.strip()
        and isinstance(issuer, str)
        and issuer.strip()
    ):
        data = {
            "reason": reason,
            "guide": guide,
            "loginUserId": login_user_id.strip(),
            "issuer": issuer.strip(),
        }
    return OperationError(
        code=ipc_errors.IDENTITY_CONFLICT,
        message=home_account_conflict_message(reason),
        data=data,
    )


@dataclass(frozen=True, slots=True)
class VerifiedIdentity:
    operation_id: str
    snapshot: IdentitySnapshot
    admission: BootstrapAdmission = field(repr=False, compare=False)


def verify_worker_commit(
    admission: BootstrapAdmission,
    result: IdentityPublicState,
    *,
    operation_id: str,
    issuer: str,
) -> VerifiedIdentity:
    admission.locks.require_active()
    require_unoverridden_owner()
    if any(not isinstance(v, str) or not v.strip() for v in (operation_id, issuer)):
        raise ValueError("expected operation and issuer must be explicit")
    if (not isinstance(result, IdentityPublicState)
            or result.operation_id != operation_id or result.state != "committed"
            or not isinstance(result.owner, str) or not result.owner.strip()
            or result.issuer != issuer
            or result.receipt.get("credentialCommitted") is not True
            or result.receipt.get("settingsCommitted") is not True):
        raise RuntimeError("identity worker has no matching complete commit receipt")
    observed = read_identity_snapshot(admission.home)
    expected_uid = result.user_id if result.user_id is not None else observed.user_id
    if observed != IdentitySnapshot(result.owner, OIDC_IDENTITY_MODE, issuer, expected_uid):
        raise RuntimeError("public identity does not match the verified worker commit")
    from mobe.core.app.onboarding.lifecycle.user_cell import ensure_login_cell

    ensure_login_cell(admission.home, admission.state_dir, observed)
    return VerifiedIdentity(operation_id, observed, admission)


def verify_promotion_identity(
    admission: BootstrapAdmission, verified: VerifiedIdentity,
) -> IdentitySnapshot:
    admission.locks.require_active()
    require_unoverridden_owner()
    if not isinstance(verified, VerifiedIdentity) or verified.admission is not admission:
        raise RuntimeError("identity verification belongs to another bootstrap admission")
    observed = read_identity_snapshot(admission.home)
    if observed != verified.snapshot or observed.owner is None:
        raise RuntimeError("public identity changed before daemon construction")
    return observed
