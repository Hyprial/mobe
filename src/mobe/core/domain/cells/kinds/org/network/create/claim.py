# Decision record (E1 ordinary organization UUID claim orchestration, 2026-12-14):
# - Splits org creation into actor-safe local prepare (picking or resuming a
#   canonical lowercase UUID4 in create-intents.json), off-turn BetterAuth
#   claim via OrgRegistryClaimPort, and actor-safe local allocation using the
#   claimed UUID as explicit directory space_id.
# - Preserves existing completed orgs and already-allocated directory spaces
#   without auto-registering them or adding background retry in this flow; the
#   owner's devices register missing ones separately (same design, 2026-12-21).
# - Same-ID idempotent resume (200 existing) is accepted only when a matching
#   local intent already reserved that UUID before the claim call.
# - Default-org collisions (409 personal_org_exists) clear the unallocated
#   local intent, allocate zero local resources, and return the verified winner
#   record for E2 discovery/admission.
# - Create intents and Tailnet use ordinary topology whatever the
#   classification ("personal" | "group").  Since 2026-12-21 the directory
#   metadata records which organization is the account's default, so a lost
#   registry can be rebuilt (docs/design/org-registry-reregistration-2026-12-21.md).
"""Off-turn organization UUID claim orchestration and ordinary create flow."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
from pathlib import Path
import threading
from typing import Any, Literal

from mobe.core.domain.cells.kinds.org.network.binding import OrgFsError, resolve_org_acl_space
from mobe.core.domain.cells.kinds.org.network.create.metadata import (
    ACCOUNT_DEFAULT,
    read_account_default,
    read_org_name,
)
from mobe.core.domain.cells.kinds.org.network.create.recovery import (
    OrgCreateResumeDenied,
    prepare_create,
    resume_acl_space,
    space_json,
    unfinished_create_reason,
    write_default_acl_policy,
)
from mobe.core.domain.cells.kinds.org.network.create.sub_org import (
    create_meta_payload,
    resolve_sub_org_context,
    sub_org_binding,
)
from mobe.core.domain.cells.kinds.org.network.lifecycle import refuse_resurrected_org
from mobe.core.domain.cells.kinds.org.network.request.ports import LOGIN_BUSY, login_busy_text
from mobe.core.domain.cells.kinds.org.network.state import (
    finish_org_create,
    org_create_intent,
    read_left_orgs,
    update_org_create,
)
from mobe.identity import (
    OrgRegistryClaimPort,
    OrgRegistryClaimResult,
    OrgRegistryConflict,
    OrgRegistryError,
    OrgRegistryInvalidRequest,
    OrgRegistryNotLoggedIn,
    OrgRegistryPrincipalMismatch,
    OrgRegistryRateLimited,
    OrgRegistryRecord,
    OrgRegistryUnauthorized,
    OrgRegistryUnavailable,
    bind_default_claim,
    bind_group_claim,
    is_canonical_uuid4,
    org_from_space_name,
    org_space_name,
)
from mobe.kernel import FileLockBusy, ProcessFileLock, ipc_errors

_CREATE_OP_TIMEOUT_SECONDS = 30.0
_CREATE_OP_GUARD = threading.Lock()
_CREATE_OP_LOCKS: dict[str, list[Any]] = {}


CreateClaimOp = Literal["ordinary", "default"]


@dataclass(frozen=True, slots=True)
class CreateClaimPlan:
    """Actor-turn pre-check plan describing whether a BetterAuth UUID claim is needed."""

    org: str
    needs_claim: bool
    candidate_space_id: str | None
    resumed_intent: bool
    existing_space_id: str | None
    parent: str | None = None
    resolved_org: str | None = None


@dataclass(frozen=True, slots=True)
class DefaultOrgClaimOutcome:
    """Narrow E2 seam result for claiming and creating the account's default org."""

    status: Literal["created", "existing_default"]
    org_id: str
    created: dict[str, Any] | None = None
    winning_org: OrgRegistryRecord | None = None


class CreateClaimFailed(Exception):
    """Internal wrapper pairing a translated OrgNetworkError with intent cleanup advice."""

    def __init__(self, error: Any, *, clear_intent: bool) -> None:
        super().__init__(str(error))
        self.error = error
        self.clear_intent = clear_intent


@contextmanager
def create_operation_lock(
    home: Path, org: str, *, timeout: float | None = None
) -> Iterator[None]:
    """Serialize prepare-claim-allocate transitions per org outside actor turns."""

    from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError

    wait_seconds = _CREATE_OP_TIMEOUT_SECONDS if timeout is None else timeout
    key = f"{Path(home)}:{org}"
    with _CREATE_OP_GUARD:
        entry = _CREATE_OP_LOCKS.get(key)
        if entry is None:
            entry = [threading.Lock(), 0]
            _CREATE_OP_LOCKS[key] = entry
        entry[1] += 1
        lock: threading.Lock = entry[0]
    acquired = False
    try:
        acquired = lock.acquire(timeout=wait_seconds)
        if not acquired:
            raise OrgNetworkError(
                "unavailable",
                f"create operation lock timed out for org {org!r}",
                {"leg": "org-registry-claim"},
            )
        locks_dir = Path(home) / "state" / "org" / "create-locks"
        digest = hashlib.sha256(org.encode("utf-8")).hexdigest()
        try:
            locks_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            flock = ProcessFileLock(locks_dir / f"org-{digest}.lock")
            flock.acquire(timeout=wait_seconds)
        except (FileLockBusy, OSError, TimeoutError) as error:
            raise OrgNetworkError(
                "unavailable",
                f"create operation file lock unavailable for org {org!r}",
                {"leg": "org-registry-claim"},
            ) from error
        try:
            yield
        finally:
            flock.release()
    finally:
        if acquired:
            lock.release()
        with _CREATE_OP_GUARD:
            entry[1] -= 1
            if entry[1] == 0 and _CREATE_OP_LOCKS.get(key) is entry:
                del _CREATE_OP_LOCKS[key]


def _translate_registry_error(
    error: BaseException,
    *,
    resumed_intent: bool,
    default_discovery: bool,
) -> CreateClaimFailed:
    from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError

    if default_discovery and isinstance(error, OrgRegistryUnavailable):
        return CreateClaimFailed(
            OrgNetworkError(error.code, "organization registry discovery failed", error.diagnostics()),
            clear_intent=False,
        )
    if busy := login_busy_text(error):
        return CreateClaimFailed(
            OrgNetworkError("unavailable", busy, {"leg": LOGIN_BUSY}), clear_intent=False,
        )
    if isinstance(error, (OrgRegistryUnavailable, OrgRegistryRateLimited)):
        return CreateClaimFailed(
            OrgNetworkError(
                "unavailable",
                f"organization registry claim unavailable ({error.detail})",
                {"leg": "org-registry-claim"},
            ),
            clear_intent=False,
        )
    if isinstance(error, OrgRegistryConflict):
        return CreateClaimFailed(
            OrgNetworkError(
                "ORG_ACTION_NOT_AUTHORIZED",
                f"organization registry claim conflict ({error.detail})",
            ),
            clear_intent=True,
        )
    if isinstance(error, OrgRegistryInvalidRequest):
        return CreateClaimFailed(
            OrgNetworkError(
                ipc_errors.INVALID_ARGUMENT,
                f"organization registry rejected the claim request ({error.detail})",
            ),
            clear_intent=True,
        )
    if isinstance(error, OrgRegistryPrincipalMismatch):
        return CreateClaimFailed(
            OrgNetworkError(
                "ORG_ACTION_NOT_AUTHORIZED",
                "organization registry claim requires the bound home identity",
            ),
            clear_intent=not resumed_intent,
        )
    if isinstance(error, (OrgRegistryNotLoggedIn, OrgRegistryUnauthorized)):
        return CreateClaimFailed(
            OrgNetworkError(
                "ORG_ACTION_NOT_AUTHORIZED",
                "organization registry claim requires an authenticated home session",
            ),
            clear_intent=not resumed_intent,
        )
    if isinstance(error, OrgRegistryError):
        return CreateClaimFailed(
            OrgNetworkError(
                "unavailable",
                f"organization registry claim failed ({error.detail})",
                {"leg": "org-registry-claim"},
            ),
            clear_intent=False,
        )
    return CreateClaimFailed(
        OrgNetworkError(
            "unavailable",
            "organization registry claim failed unexpectedly",
            {"leg": "org-registry-claim"},
        ),
        clear_intent=False,
    )


def _prepare_verified_default_org(
    service: Any,
    org: str,
    *,
    verified_default_org_id: str,
    initial_name: str | None,
) -> CreateClaimPlan:
    from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError

    if not is_canonical_uuid4(verified_default_org_id):
        raise OrgNetworkError(
            ipc_errors.INVALID_ARGUMENT,
            "verified_default_org_id must be a canonical lowercase UUID4",
        )
    left = set(read_left_orgs(service._home))
    matched_space = None
    matched_org = None
    for space in service._fs.spaces():
        if space.space_id != verified_default_org_id:
            continue
        candidate_org = org_from_space_name(space.name, space_id=space.space_id)
        if candidate_org is not None:
            matched_space = space
            matched_org = candidate_org
            break
    if matched_space is not None and matched_org != org:
        raise OrgNetworkError(
            "ORG_ACTION_NOT_AUTHORIZED",
            "verified default UUID belongs to an unrelated local space",
        )
    if matched_space is not None and matched_org is not None:
        if matched_org in left or org_space_name(matched_org) in left:
            raise OrgNetworkError(
                "ORG_ACTION_NOT_AUTHORIZED",
                f"verified default org {matched_org!r} was left on this home",
            )
        refuse_resurrected_org(service, matched_org)
        parent_org, _tailnet = sub_org_binding(
            service._fs, service._home, matched_org, space_id=matched_space.space_id
        )
        if parent_org is not None:
            raise OrgNetworkError(
                "ORG_ACTION_NOT_AUTHORIZED",
                f"verified default org {matched_org!r} cannot be a sub-org",
            )
        pending = org_create_intent(service._home, matched_org)
        acl_info, binding_reason = resolve_org_acl_space(service._fs, matched_org)
        incomplete_reason = (
            unfinished_create_reason(service._fs, matched_space, acl_info)
            if acl_info is not None
            else None
        )
        needs_finalize = (
            acl_info is None or pending is not None or incomplete_reason is not None
        )
        if not needs_finalize:
            service._require_allows(org=matched_org, action="create", resource="org")
            return CreateClaimPlan(
                org=org,
                needs_claim=False,
                candidate_space_id=matched_space.space_id,
                resumed_intent=False,
                existing_space_id=matched_space.space_id,
                parent=None,
                resolved_org=matched_org,
            )
        try:
            prepare_create(
                fs=service._fs,
                home=service._home,
                node_id=service._node_id,
                owner=service._owner,
                org=matched_org,
                existing=matched_space,
                acl_space=acl_info,
                binding_reason=binding_reason or incomplete_reason,
                now=service._now,
                log=service._log,
                reserve_uuid=False,
                claim_op="default",
                initial_name=initial_name,
                requested_space_id=verified_default_org_id,
            )
        except OrgCreateResumeDenied as error:
            raise OrgNetworkError("ORG_ACTION_NOT_AUTHORIZED", str(error)) from error
        return CreateClaimPlan(
            org=org,
            needs_claim=False,
            candidate_space_id=matched_space.space_id,
            resumed_intent=pending is not None,
            existing_space_id=matched_space.space_id,
            parent=None,
            resolved_org=matched_org,
        )

    name = org_space_name(org)
    if service._find_space(name) is not None:
        raise OrgNetworkError(
            "ORG_ACTION_NOT_AUTHORIZED",
            f"existing local org {org!r} does not match verified default UUID",
        )
    pending = org_create_intent(service._home, org)
    if (
        pending is not None
        and pending.get("claimOp") == "default"
        and pending.get("directorySpaceId") == verified_default_org_id
    ):
        refuse_resurrected_org(service, org)
        try:
            prepare_create(
                fs=service._fs,
                home=service._home,
                node_id=service._node_id,
                owner=service._owner,
                org=org,
                existing=None,
                acl_space=None,
                binding_reason=None,
                now=service._now,
                log=service._log,
                reserve_uuid=True,
                claim_op="default",
                uuid_factory=getattr(service, "_uuid_factory", None),
                initial_name=initial_name,
                requested_space_id=verified_default_org_id,
            )
        except OrgCreateResumeDenied as error:
            raise OrgNetworkError("ORG_ACTION_NOT_AUTHORIZED", str(error)) from error
        return CreateClaimPlan(
            org=org,
            needs_claim=True,
            candidate_space_id=verified_default_org_id,
            resumed_intent=True,
            existing_space_id=None,
            parent=None,
            resolved_org=org,
        )
    raise OrgNetworkError(
        "ORG_ACTION_NOT_AUTHORIZED",
        "verified default org UUID is not present locally; use ordinary admission",
    )


def _refuse_inactive_create(service: Any, org: str) -> None:
    refuse_resurrected_org(service, org)
    if org in read_left_orgs(service._home):
        raise OrgFsError("unknown-space", {"org": org, "space": org_space_name(org)})


def prepare_create_claim(
    service: Any,
    org: str,
    *,
    parent: str | None = None,
    reserve_uuid: bool = True,
    claim_op: CreateClaimOp = "ordinary",
    verified_default_org_id: str | None = None,
    initial_name: str | None = None,
    requested_space_id: str | None = None,
) -> CreateClaimPlan:
    """Actor-safe local pre-check that picks or resumes the intent UUID4 before claim I/O."""

    from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError

    if claim_op not in ("ordinary", "default"):
        raise OrgNetworkError(
            ipc_errors.INVALID_ARGUMENT,
            "claim_op must be 'ordinary' or 'default'",
        )
    if claim_op == "default" and parent is not None:
        raise OrgNetworkError(
            ipc_errors.INVALID_ARGUMENT,
            "default organization creation cannot name a parent",
        )
    if verified_default_org_id is not None:
        if claim_op != "default":
            raise OrgNetworkError(
                ipc_errors.INVALID_ARGUMENT,
                "verified_default_org_id is valid only for default organization claims",
            )
        return _prepare_verified_default_org(
            service,
            org,
            verified_default_org_id=verified_default_org_id,
            initial_name=initial_name,
        )

    name = org_space_name(org)
    if requested_space_id is not None:
        if not is_canonical_uuid4(requested_space_id):
            raise OrgNetworkError(
                ipc_errors.INVALID_ARGUMENT,
                "requested directory space ID must be a canonical lowercase UUID4",
            )
        if any(
            space.space_id == requested_space_id and space.name != name
            for space in service._fs.spaces()
        ):
            raise OrgNetworkError(
                "ORG_ACTION_NOT_AUTHORIZED",
                "requested UUID belongs to an unrelated local space",
            )
    _refuse_inactive_create(service, org)
    candidate = service._find_space(name)
    existing = (
        candidate
        if candidate is not None
        and (requested_space_id is None or candidate.space_id == requested_space_id)
        else None
    )
    pending = org_create_intent(service._home, org)
    binding_reason: str | None = None
    incomplete_reason: str | None = None
    if existing is not None:
        acl_info, binding_reason = resolve_org_acl_space(service._fs, org)
        if acl_info is not None:
            incomplete_reason = unfinished_create_reason(service._fs, existing, acl_info)
            if pending is None and incomplete_reason is None:
                service._require_allows(org=org, action="create", resource="org")
    else:
        acl_info = None
    binding_reason = binding_reason or incomplete_reason
    needs_finalize = acl_info is None or pending is not None or incomplete_reason is not None
    sub_context = resolve_sub_org_context(
        service,
        org,
        explicit_parent=parent,
        existing=existing,
        pending=pending,
        existing_active=existing is not None and not needs_finalize,
    )
    if claim_op == "default" and existing is not None:
        if (
            not needs_finalize
            or pending is None
            or pending.get("claimOp") != "default"
            or pending.get("directorySpaceId") != existing.space_id
        ):
            raise OrgNetworkError(
                "ORG_ACTION_NOT_AUTHORIZED",
                f"existing local org {org!r} collides with unverified default creation",
            )
    if not needs_finalize:
        assert existing is not None
        return CreateClaimPlan(
            org=org,
            needs_claim=False,
            candidate_space_id=existing.space_id,
            resumed_intent=False,
            existing_space_id=existing.space_id,
            parent=parent,
            resolved_org=org,
        )
    prior_reserved_id = pending.get("directorySpaceId") if pending is not None else None
    prior_claim_op = pending.get("claimOp") if pending is not None else None
    try:
        intent = prepare_create(
            fs=service._fs,
            home=service._home,
            node_id=service._node_id,
            owner=service._owner,
            org=org,
            existing=existing,
            acl_space=acl_info,
            binding_reason=binding_reason,
            now=service._now,
            log=service._log,
            parent=sub_context.parent_org if sub_context else None,
            parent_space_id=sub_context.parent_space_id if sub_context else None,
            tailnet_id=sub_context.tailnet_id if sub_context else None,
            reserve_uuid=reserve_uuid and existing is None and requested_space_id is None,
            claim_op=claim_op,
            uuid_factory=getattr(service, "_uuid_factory", None),
            initial_name=initial_name,
            requested_space_id=requested_space_id,
        )
    except OrgCreateResumeDenied as error:
        raise OrgNetworkError("ORG_ACTION_NOT_AUTHORIZED", str(error)) from error
    if existing is not None:
        return CreateClaimPlan(
            org=org,
            needs_claim=False,
            candidate_space_id=existing.space_id,
            resumed_intent=pending is not None,
            existing_space_id=existing.space_id,
            parent=parent,
            resolved_org=org,
        )
    candidate_id = intent.get("directorySpaceId")
    return CreateClaimPlan(
        org=org,
        needs_claim=True,
        candidate_space_id=candidate_id,
        resumed_intent=(
            isinstance(prior_reserved_id, str)
            and prior_reserved_id == candidate_id
            and prior_claim_op == claim_op
        ),
        existing_space_id=None,
        parent=parent,
        resolved_org=org,
    )


def abort_unallocated_create_intent(
    service: Any,
    org: str,
    expected_space_id: str | None = None,
) -> bool:
    """Clear a local create intent only when no directory space has been allocated."""

    name = org_space_name(org)
    existing = service._find_space(name)
    if existing is not None and (
        expected_space_id is None or existing.space_id == expected_space_id
    ):
        return False
    pending = org_create_intent(service._home, org)
    if pending is None:
        return False
    if expected_space_id is not None and pending.get("directorySpaceId") != expected_space_id:
        return False
    finish_org_create(service._home, org)
    return True


def execute_create_claim(
    claim_fn: Callable[[str], OrgRegistryClaimResult] | None,
    plan: CreateClaimPlan,
    *,
    allow_existing_default: bool = False,
    network_isolated: bool = False,
    default_discovery: bool = False,
) -> OrgRegistryClaimResult:
    """Run the bound BetterAuth UUID claim off-turn and validate outcome and UUID."""

    from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError

    if not plan.needs_claim or not is_canonical_uuid4(plan.candidate_space_id):
        raise CreateClaimFailed(
            OrgNetworkError(
                ipc_errors.INVALID_ARGUMENT,
                "create claim requires a canonical UUID4 candidate",
            ),
            clear_intent=False,
        )
    candidate_id = plan.candidate_space_id
    assert candidate_id is not None
    if network_isolated:
        raise CreateClaimFailed(
            OrgNetworkError(
                "unavailable",
                "organization registry claim is unavailable while network access is disabled",
                {"leg": "org-registry-claim"},
            ),
            clear_intent=not plan.resumed_intent,
        )
    if claim_fn is None:
        raise CreateClaimFailed(
            OrgNetworkError(
                "ORG_ACTION_NOT_AUTHORIZED",
                "organization registry claim port is required",
            ),
            clear_intent=not plan.resumed_intent,
        )
    try:
        result = claim_fn(candidate_id)
    except Exception as error:
        raise _translate_registry_error(
            error,
            resumed_intent=plan.resumed_intent,
            default_discovery=default_discovery,
        ) from None

    if not isinstance(result, OrgRegistryClaimResult):
        raise CreateClaimFailed(
            OrgNetworkError(
                "unavailable",
                "organization registry returned an invalid claim result",
                {"leg": "org-registry-claim"},
            ),
            clear_intent=False,
        )
    if result.outcome == "created":
        if result.org.org_id != candidate_id:
            raise CreateClaimFailed(
                OrgNetworkError(
                    "unavailable",
                    "organization registry returned a mismatched claimed UUID",
                    {"leg": "org-registry-claim"},
                ),
                clear_intent=False,
            )
        return result
    if result.outcome == "existing":
        if result.org.org_id != candidate_id:
            raise CreateClaimFailed(
                OrgNetworkError(
                    "unavailable",
                    "organization registry returned a mismatched resumed UUID",
                    {"leg": "org-registry-claim"},
                ),
                clear_intent=False,
            )
        if not plan.resumed_intent:
            raise CreateClaimFailed(
                OrgNetworkError(
                    "ORG_ACTION_NOT_AUTHORIZED",
                    "same-ID registry resume requires a matching local create intent",
                ),
                clear_intent=True,
            )
        return result
    if result.outcome == "default_exists":
        if not allow_existing_default or result.org.org_id == candidate_id:
            raise CreateClaimFailed(
                OrgNetworkError(
                    "unavailable",
                    "organization registry returned an unexpected default winner",
                    {"leg": "org-registry-claim"},
                ),
                clear_intent=False,
            )
        return result
    raise CreateClaimFailed(
        OrgNetworkError(
            "unavailable",
            "organization registry returned an unsupported claim outcome",
            {"leg": "org-registry-claim"},
        ),
        clear_intent=False,
    )


def run_org_create(
    service: Any,
    org: str,
    *,
    parent: str | None = None,
    claimed_space_id: str | None = None,
    initial_name: str | None = None,
    update_create: Callable[..., dict[str, str | None]] = update_org_create,
) -> dict[str, Any]:
    """Create or resume an org's ordinary directory, ACL, owner-cell, and Tailnet."""

    from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError

    claim_required = claimed_space_id is None and getattr(service, "_org_registry_claim", None) is not None
    if claimed_space_id is None and org.startswith("group-"):
        encoded_id = org.removeprefix("group-")
        if is_canonical_uuid4(encoded_id):
            claimed_space_id = encoded_id
    if claim_required:
        plan = prepare_create_claim(
            service,
            org,
            parent=parent,
            reserve_uuid=True,
            claim_op="ordinary",
            initial_name=initial_name,
            requested_space_id=claimed_space_id,
        )
        if plan.needs_claim:
            try:
                execute_create_claim(
                    bind_group_claim(service._org_registry_claim),
                    plan,
                    allow_existing_default=False,
                    network_isolated=bool(getattr(service, "_network_isolated", False)),
                )
            except CreateClaimFailed as failure:
                if failure.clear_intent:
                    abort_unallocated_create_intent(service, org, plan.candidate_space_id)
                raise failure.error from None
            claimed_space_id = plan.candidate_space_id

    name = org_space_name(org)
    if claimed_space_id is not None:
        if not is_canonical_uuid4(claimed_space_id):
            raise OrgNetworkError(
                ipc_errors.INVALID_ARGUMENT,
                "claimed directory space ID must be a canonical lowercase UUID4",
            )
        if any(
            space.space_id == claimed_space_id and space.name != name
            for space in service._fs.spaces()
        ):
            raise OrgNetworkError(
                "ORG_ACTION_NOT_AUTHORIZED",
                "claimed UUID belongs to an unrelated local space",
            )
    _refuse_inactive_create(service, org)
    candidate = service._find_space(name)
    existing = (
        candidate
        if candidate is not None
        and (claimed_space_id is None or candidate.space_id == claimed_space_id)
        else None
    )
    pending = org_create_intent(service._home, org)
    binding_reason: str | None = None
    incomplete_reason: str | None = None
    if existing is not None:
        acl_info, binding_reason = resolve_org_acl_space(service._fs, org)
        if acl_info is not None:
            incomplete_reason = unfinished_create_reason(service._fs, existing, acl_info)
            if pending is None and incomplete_reason is None:
                service._require_allows(org=org, action="create", resource="org")
        acl_existed = acl_info is not None
    else:
        acl_info = None
        acl_existed = False
    binding_reason = binding_reason or incomplete_reason
    needs_policy = acl_info is None or incomplete_reason == "missing-acl-policy"
    needs_finalize = acl_info is None or pending is not None or incomplete_reason is not None
    sub_context = resolve_sub_org_context(
        service,
        org,
        explicit_parent=parent,
        existing=existing,
        pending=pending,
        existing_active=existing is not None and not needs_finalize,
    )
    if needs_finalize:
        try:
            intent = prepare_create(
                fs=service._fs,
                home=service._home,
                node_id=service._node_id,
                owner=service._owner,
                org=org,
                existing=existing,
                acl_space=acl_info,
                binding_reason=binding_reason,
                now=service._now,
                log=service._log,
                parent=sub_context.parent_org if sub_context else None,
                parent_space_id=sub_context.parent_space_id if sub_context else None,
                tailnet_id=sub_context.tailnet_id if sub_context else None,
                initial_name=initial_name,
                requested_space_id=claimed_space_id,
            )
        except OrgCreateResumeDenied as error:
            raise OrgNetworkError("ORG_ACTION_NOT_AUTHORIZED", str(error)) from error
    else:
        intent = None
    if existing is None:
        if claimed_space_id is not None:
            if not is_canonical_uuid4(claimed_space_id):
                raise OrgNetworkError(
                    ipc_errors.INVALID_ARGUMENT,
                    "claimed directory space ID must be a canonical lowercase UUID4",
                )
            if intent is None or intent.get("directorySpaceId") != claimed_space_id:
                raise OrgNetworkError(
                    "ORG_ACTION_NOT_AUTHORIZED",
                    f"claimed UUID for org {org!r} does not match the local create intent",
                )
            info = service._fs.create_space(name, space_id=claimed_space_id)
            if info.space_id != claimed_space_id:
                raise OrgNetworkError(
                    "unavailable",
                    f"storage did not preserve claimed spaceId for org {org!r}",
                )
            _refuse_inactive_create(service, org)
        else:
            info = service._fs.create_space(name)
        intent = update_create(service._home, org, directory_space_id=info.space_id)
    else:
        info = existing

    def mark_creating() -> None:
        service._store.put_org_meta(org, create_meta_payload("creating", sub_context))

    if acl_info is None:
        assert intent is not None
        try:
            acl_info = resume_acl_space(
                fs=service._fs,
                home=service._home,
                org=org,
                directory=info,
                intent=intent,
                recovering=existing is not None,
                mark_creating=mark_creating,
            )
        except OrgCreateResumeDenied as error:
            raise OrgNetworkError("ORG_ACTION_NOT_AUTHORIZED", str(error)) from error
    if needs_finalize:
        if needs_policy:
            write_default_acl_policy(service._fs, acl_info.space_id)
        if sub_context is None:
            from ..authorities import install_policy

            install_policy(
                service._fs, acl_info.space_id, (intent or {}).get("claimOp") or "ordinary", service._node_id
            )
        meta_update: dict[str, Any] = {"aclSpaceId": acl_info.space_id}
        if read_account_default(service._fs, info.space_id) is None:
            meta_update[ACCOUNT_DEFAULT] = sub_context is None and (intent or {}).get("claimOp") == "default"
        recorded_name = None if intent is None else intent.get("initialName")
        if isinstance(recorded_name, str) and read_org_name(service._fs, info.space_id) is None:
            meta_update["orgName"] = recorded_name
        service._fs.update_space_meta(info.space_id, meta_update)
    service._store.ensure_org_directory_roots(org)
    if (existing is None or pending is not None) and service._ensure_owner_cell is not None:
        service._ensure_owner_cell(org, info.space_id)
    if not service._network_isolated:
        service._ensure_new_tailnet(info, sub_context=sub_context)
    finish_org_create(service._home, org)
    if service._network_isolated:
        tailnet_initialized = False
        published = None
    else:
        tailnet_initialized = True
        try:
            service._publish_into(org)
            published = True
        except (OrgNetworkError, OrgFsError, OSError) as error:
            published = False
            service._log(
                "warn",
                "org",
                "org.create.publish-skipped",
                org=org,
                reason=getattr(error, "code", None) or type(error).__name__,
            )
    service._store.put_org_meta(org, create_meta_payload("active", sub_context))
    service._log("info", "org", "org.create", org=org, spaceId=info.space_id)
    result = {
        "org": org,
        "spaceId": info.space_id,
        "aclSpaceId": acl_info.space_id,
        "name": read_org_name(service._fs, info.space_id),
        "space": space_json(info),
        "aclSpace": space_json(acl_info),
        "existed": existing is not None,
        "aclExisted": acl_existed,
        "tailnetInitialized": tailnet_initialized,
        "published": published,
        "devicePublished": published,
    }
    if sub_context is not None:
        result["parent"] = sub_context.parent_org
        result["parentSpaceId"] = sub_context.parent_space_id
        result["tailnetId"] = sub_context.tailnet_id
    return result


def create_default_org(
    service: Any,
    org: str,
    *,
    registry_claim: OrgRegistryClaimPort | None = None,
    timeout: float | None = None,
    verified_default_org_id: str | None = None,
    initial_name: str = "我的个人组织",
) -> DefaultOrgClaimOutcome:
    """Direct service-level narrow E2 seam for claiming and creating the default root org."""

    from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
    from .metadata import validate_name

    initial_name = validate_name(initial_name)
    port = registry_claim if registry_claim is not None else getattr(service, "_org_registry_claim", None)
    requested_space_id = org.removeprefix("group-") if org.startswith("group-") else None
    if not is_canonical_uuid4(requested_space_id):
        requested_space_id = None
    plan = prepare_create_claim(
        service,
        org,
        parent=None,
        reserve_uuid=True,
        claim_op="default",
        verified_default_org_id=verified_default_org_id,
        requested_space_id=requested_space_id,
        initial_name=initial_name,
    )
    if not plan.needs_claim:
        target_org = plan.resolved_org or org
        created = service.create(target_org, initial_name=initial_name)
        return DefaultOrgClaimOutcome(
            status="created",
            org_id=str(created["spaceId"]),
            created=created,
            winning_org=None,
        )
    if port is None:
        if not plan.resumed_intent:
            abort_unallocated_create_intent(service, org, plan.candidate_space_id)
        raise OrgNetworkError(
            "ORG_ACTION_NOT_AUTHORIZED",
            "organization registry claim port is required for default org creation",
        )
    try:
        claim_result = execute_create_claim(
            bind_default_claim(port, timeout=timeout),
            plan,
            allow_existing_default=True,
            network_isolated=bool(getattr(service, "_network_isolated", False)),
        )
    except CreateClaimFailed as failure:
        if failure.clear_intent:
            abort_unallocated_create_intent(service, org, plan.candidate_space_id)
        raise failure.error from None
    if claim_result.outcome == "default_exists":
        abort_unallocated_create_intent(service, org, plan.candidate_space_id)
        return DefaultOrgClaimOutcome(
            status="existing_default",
            org_id=claim_result.org.org_id,
            created=None,
            winning_org=claim_result.org,
        )
    created = service.create(org, claimed_space_id=plan.candidate_space_id, initial_name=initial_name)
    return DefaultOrgClaimOutcome(
        status="created",
        org_id=str(created["spaceId"]),
        created=created,
        winning_org=claim_result.org,
    )


__all__ = [
    "CreateClaimFailed",
    "CreateClaimPlan",
    "DefaultOrgClaimOutcome",
    "abort_unallocated_create_intent",
    "create_default_org",
    "create_operation_lock",
    "execute_create_claim",
    "prepare_create_claim",
    "run_org_create",
]
