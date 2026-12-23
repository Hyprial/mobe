"""Durable creator fencing and recovery for ``org.create``."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from functools import wraps
import json
from pathlib import Path
from threading import RLock
from typing import Any
import uuid

from mobe.core.domain.cells.kinds.org.network.binding import (
    ACL_POLICY_DOC,
    REFUSED_ACL_SPACE,
    resolve_org_acl_space,
)
from mobe.core.domain.cells.kinds.org.network.create.sub_org import (
    extract_meta_sub_org_binding,
    validate_repair_sub_org_binding,
)
from mobe.core.domain.cells.kinds.org.network.state import (
    begin_org_create,
    inspect_org_create_intent,
    org_create_intent,
    update_org_create,
)
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFs, OrgFsError
from mobe.identity import (
    ORG_META_DOC,
    default_role_grants_document,
    org_from_space_name,
    org_space_name,
)
from mobe.core.domain.cells.kinds.user.interface import is_canonical_uuid4
from mobe.kernel import canonical_user_uri

_CREATE_LOCK = RLock()

_RECOVERABLE_BINDING_REASONS = frozenset(
    {
        "missing-acl-binding",
        "unknown-acl-space-id",
        "acl-owner-mismatch",
        "missing-acl-policy",
        "missing-directory-entry",
    }
)


def serialized_create(operation: Callable[..., Any]) -> Callable[..., Any]:
    """Serialize create transactions inside the single daemon process."""

    @wraps(operation)
    def locked(*args: Any, **kwargs: Any) -> Any:
        with _CREATE_LOCK:
            return operation(*args, **kwargs)

    return locked


class OrgCreateResumeDenied(RuntimeError):
    """The interrupted create belongs to another creator or space."""


def prepare_create(
    *,
    fs: OrgFs,
    home: Path,
    node_id: str,
    owner: str,
    org: str,
    existing: Any | None,
    acl_space: Any | None,
    binding_reason: str | None,
    now: Callable[[], datetime],
    log: Callable[..., None],
    parent: str | None = None,
    parent_space_id: str | None = None,
    tailnet_id: str | None = None,
    reserve_uuid: bool = False,
    claim_op: str | None = None,
    uuid_factory: Callable[[], str] | None = None,
    initial_name: str | None = None,
    requested_space_id: str | None = None,
) -> dict[str, str | None]:
    """Create or validate the local intent and bind its directory ID."""

    if requested_space_id is not None and not is_canonical_uuid4(requested_space_id):
        raise OrgCreateResumeDenied("requested directory space ID must be a canonical lowercase UUID4")
    if existing is not None and requested_space_id is not None and existing.space_id != requested_space_id:
        raise OrgCreateResumeDenied(
            f"existing directory space for org {org!r} does not match the requested UUID"
        )
    principal = canonical_user_uri(owner)
    intent = org_create_intent(home, org)
    directory_hint = requested_space_id
    if directory_hint is None and reserve_uuid and intent is not None:
        directory_hint = intent.get("directorySpaceId")
    if existing is None and directory_hint is None and fs.has_refused_space():
        raise OrgFsError("unavailable", {"message": "a refused space may contain the organization directory"})
    if existing is not None and binding_reason == REFUSED_ACL_SPACE:
        raise _acl_unavailable(fs.space_meta(existing.space_id)["aclSpaceId"])
    if intent is not None:
        _require_matching_intent(
            org,
            intent,
            node_id=node_id,
            owner=principal,
            initial_name=initial_name,
        )
        if requested_space_id is not None and intent.get("directorySpaceId") not in (
            None,
            requested_space_id,
        ):
            raise OrgCreateResumeDenied(
                f"interrupted creation of org {org!r} names another space"
            )
        if claim_op is not None:
            recorded_op = intent.get("claimOp")
            if recorded_op is not None and recorded_op != claim_op:
                raise OrgCreateResumeDenied(
                    f"interrupted creation of org {org!r} belongs to another claim operation"
                )
            if recorded_op is None and existing is None:
                if intent.get("directorySpaceId") is not None or claim_op != "ordinary":
                    raise OrgCreateResumeDenied(
                        f"interrupted creation of org {org!r} cannot be resumed by claim operation {claim_op!r}"
                    )
        if intent.get("parent") != parent:
            raise OrgCreateResumeDenied(
                f"interrupted creation of org {org!r} names another parent"
            )
        if parent is not None:
            if (
                not parent_space_id
                or not tailnet_id
                or intent.get("parentSpaceId") != parent_space_id
                or intent.get("tailnetId") != tailnet_id
            ):
                raise OrgCreateResumeDenied(
                    f"interrupted creation of org {org!r} has mismatched parentSpaceId or tailnetId"
                )
        elif intent.get("parentSpaceId") is not None or intent.get("tailnetId") is not None:
            raise OrgCreateResumeDenied(
                f"interrupted creation of top-level org {org!r} carries sub-org binding"
            )
    elif existing is not None:
        if (
            existing.owner != principal
            or binding_reason not in _RECOVERABLE_BINDING_REASONS
        ):
            raise OrgCreateResumeDenied(
                f"interrupted creation of org {org!r} belongs to another creator"
            )
        try:
            recorded = extract_meta_sub_org_binding(fs, org, existing.space_id)
        except (RuntimeError, ValueError) as error:
            raise OrgCreateResumeDenied(str(error)) from error
        if parent is not None:
            if (
                not parent_space_id
                or not tailnet_id
                or recorded is None
                or recorded != (org_space_name(parent), parent_space_id, tailnet_id)
            ):
                raise OrgCreateResumeDenied(
                    f"existing top-level org {org!r} cannot be reparented to {parent!r} without matching sub-org metadata"
                )
        elif (
            recorded is not None
            or parent_space_id is not None
            or tailnet_id is not None
        ):
            raise OrgCreateResumeDenied(
                f"interrupted creation of org {org!r} has conflicting top-level and sub-org metadata"
            )
        log(
            "warn",
            "org",
            "org.create.legacy-resume",
            org=org,
            spaceId=existing.space_id,
            reason=binding_reason,
        )
        intent = _new_intent(
            home,
            org,
            node_id,
            principal,
            now,
            parent=parent,
            parent_space_id=parent_space_id,
            tailnet_id=tailnet_id,
            initial_name=initial_name,
        )
    else:
        picked_id: str | None = requested_space_id
        if reserve_uuid and picked_id is None:
            picked_id = _pick_uuid4(uuid_factory)
        intent = _new_intent(
            home,
            org,
            node_id,
            principal,
            now,
            directory_space_id=picked_id,
            claim_op=claim_op if reserve_uuid or requested_space_id is not None else None,
            parent=parent,
            parent_space_id=parent_space_id,
            tailnet_id=tailnet_id,
            initial_name=initial_name,
        )
    intended_acl = intent.get("aclSpaceId")
    if acl_space is None and intended_acl is not None and fs.has_refused_space(intended_acl):
        raise _acl_unavailable(intended_acl)
    if acl_space is not None and intended_acl not in (
        None,
        acl_space.space_id,
    ):
        raise OrgCreateResumeDenied(
            f"interrupted creation of org {org!r} names another ACL space"
        )
    if existing is None:
        if reserve_uuid or requested_space_id is not None:
            intended = intent.get("directorySpaceId")
            if intended is None:
                picked_id = requested_space_id or _pick_uuid4(uuid_factory)
                return update_org_create(
                    home,
                    org,
                    directory_space_id=picked_id,
                    claim_op=claim_op,
                )
            if not is_canonical_uuid4(intended):
                raise OrgCreateResumeDenied(
                    f"interrupted creation of org {org!r} has invalid directorySpaceId"
                )
        return intent
    intended_space = intent.get("directorySpaceId")
    if intended_space not in (None, existing.space_id):
        raise OrgCreateResumeDenied(
            f"interrupted creation of org {org!r} names another space"
        )
    if intended_space is None:
        return update_org_create(home, org, directory_space_id=existing.space_id)
    return intent


def _acl_unavailable(space_id: object) -> OrgFsError:
    return OrgFsError("unavailable", {
        "spaceId": space_id,
        "message": "repair the storage and restart the daemon to recover the unavailable ACL space",
    })


def resume_acl_space(
    *,
    fs: OrgFs,
    home: Path,
    org: str,
    directory: Any,
    intent: Mapping[str, str | None],
    recovering: bool,
    mark_creating: Callable[[], None],
) -> Any:
    """Check ACL availability before marking creation and recovering either crash window."""

    intended_acl = intent.get("aclSpaceId")
    if intended_acl is not None:
        matches = [space for space in fs.spaces() if space.space_id == intended_acl]
        if not matches and fs.has_refused_space(intended_acl):
            raise _acl_unavailable(intended_acl)
        if len(matches) != 1 or matches[0].owner != directory.owner:
            raise OrgCreateResumeDenied(
                f"interrupted creation of org {org!r} has an invalid ACL space"
            )
        return matches[0]
    acl_name = f"{org_space_name(org)}-acl"
    candidates = _acl_recovery_candidates(fs, acl_name, directory.owner, intent)
    if len(candidates) > 1:
        raise OrgFsError(
            "ambiguous-space", {"space": acl_name, "count": len(candidates)}
        )
    if recovering and not candidates and fs.has_refused_space():
        raise OrgFsError("unavailable", {"message": "a refused space may contain the ACL"})
    if candidates:
        acl_space = candidates[0]
    else:
        mark_creating()
        acl_space = fs.create_space(acl_name)
    update_org_create(home, org, acl_space_id=acl_space.space_id)
    return acl_space


def _acl_recovery_candidates(
    fs: OrgFs, acl_name: str, owner: str, intent: Mapping[str, str | None],
) -> list[Any]:
    started_at = str(intent["startedAt"])
    return [
        space
        for space in fs.spaces()
        if space.name == acl_name and space.owner == owner and space.created_at >= started_at
    ]


def space_json(info: Any) -> dict[str, Any]:
    return {
        "spaceId": info.space_id,
        "name": info.name,
        "owner": info.owner,
        "createdAt": info.created_at,
    }


def write_default_acl_policy(fs: OrgFs, space_id: str) -> None:
    """Idempotently install the default role grants in an ACL space."""

    try:
        fs.mkdir(space_id, "policy")
    except OrgFsError as error:
        if error.code != "invalid-argument" or "already exists" not in str(error):
            raise
    fs.write_text(
        space_id,
        ACL_POLICY_DOC,
        json.dumps(
            default_role_grants_document(), sort_keys=True, separators=(",", ":")
        ),
    )


def unfinished_create_reason(
    fs: OrgFs, directory: Any, acl_space: Any
) -> str | None:
    """Return a missing create artifact without interpreting custom content."""

    for space_id, path, reason in (
        (acl_space.space_id, ACL_POLICY_DOC, "missing-acl-policy"),
        (directory.space_id, ORG_META_DOC, "missing-directory-entry"),
    ):
        try:
            fs.read_text(space_id, path)
        except OrgFsError as error:
            if error.code == "unknown-doc":
                return reason
    return None


def repair_candidates(
    fs: OrgFs,
    *,
    home: Path,
    node_id: str,
    owner: str,
    org: str | None,
    service: Any | None = None,
) -> list[dict[str, Any]]:
    """List uniquely named directory spaces with incomplete create artifacts."""

    names: dict[str, list[Any]] = {}
    for space in fs.spaces():
        candidate_org = org_from_space_name(space.name, space_id=space.space_id)
        if candidate_org is not None:
            names.setdefault(candidate_org, []).append(space)
    candidates: list[dict[str, Any]] = []
    for candidate_org, spaces in sorted(names.items()):
        if org is not None and candidate_org != org or len(spaces) != 1:
            continue
        space = spaces[0]
        acl_space, reason = resolve_org_acl_space(fs, candidate_org)
        if reason == REFUSED_ACL_SPACE:
            if org is not None:
                raise _acl_unavailable(fs.space_meta(space.space_id)["aclSpaceId"])
            candidates.append({
                "org": candidate_org, "spaceId": space.space_id, "reason": reason, "repairable": False,
            })
            continue
        if acl_space is not None:
            reason = unfinished_create_reason(fs, space, acl_space)
        if reason not in _RECOVERABLE_BINDING_REASONS:
            continue
        intent, intent_error = inspect_org_create_intent(home, candidate_org)
        intended_acl = None if intent is None else intent.get("aclSpaceId")
        repairable = (
            intent_error is None
            and space.owner == canonical_user_uri(owner)
            and (
                intent is None
                or (
                    intent.get("nodeId") == node_id
                    and intent.get("owner") == canonical_user_uri(owner)
                    and intent.get("directorySpaceId") in (None, space.space_id)
                    and (
                        intended_acl is None
                        or acl_space is not None
                        and intended_acl == acl_space.space_id
                    )
                )
            )
        )
        if repairable and acl_space is None and fs.has_refused_space():
            acl_name = f"{org_space_name(candidate_org)}-acl"
            repairable = intent is not None and len(_acl_recovery_candidates(fs, acl_name, space.owner, intent)) == 1
            if not repairable:
                reason = "acl-recovery-unavailable"
        candidate: dict[str, Any] = {
            "org": candidate_org,
            "spaceId": space.space_id,
            "reason": reason,
            "repairable": repairable,
        }
        if intent_error is not None:
            candidate["error"] = intent_error
        else:
            sub_check = validate_repair_sub_org_binding(
                fs,
                home=home,
                owner=owner,
                org=candidate_org,
                space_id=space.space_id,
                intent=intent,
                service=service,
            )
            if sub_check is not None:
                sub_fields, sub_error = sub_check
                candidate.update(sub_fields)
                if sub_error is not None:
                    candidate["repairable"] = False
                    candidate["error"] = sub_error
        candidates.append(candidate)
    return candidates


def _pick_uuid4(uuid_factory: Callable[[], str] | None) -> str:
    candidate = str(uuid.uuid4()) if uuid_factory is None else uuid_factory()
    if not is_canonical_uuid4(candidate):
        raise ValueError("directory space UUID must be a canonical lowercase UUID4")
    return candidate


def _new_intent(
    home: Path,
    org: str,
    node_id: str,
    owner: str,
    now: Callable[[], datetime],
    *,
    directory_space_id: str | None = None,
    claim_op: str | None = None,
    parent: str | None = None,
    parent_space_id: str | None = None,
    tailnet_id: str | None = None,
    initial_name: str | None = None,
) -> dict[str, str | None]:
    return begin_org_create(
        home,
        org=org,
        node_id=node_id,
        owner=owner,
        started_at=now().isoformat(),
        initial_name=initial_name,
        directory_space_id=directory_space_id,
        claim_op=claim_op,
        parent=parent,
        parent_space_id=parent_space_id,
        tailnet_id=tailnet_id,
    )


def _require_matching_intent(
    org: str,
    intent: Mapping[str, str | None],
    *,
    node_id: str,
    owner: str,
    initial_name: str | None,
) -> None:
    if intent.get("nodeId") != node_id or intent.get("owner") != owner:
        raise OrgCreateResumeDenied(
            f"interrupted creation of org {org!r} belongs to another creator"
        )
    if initial_name is not None and intent.get("initialName") != initial_name:
        raise OrgCreateResumeDenied(
            f"interrupted creation of org {org!r} belongs to another initial name"
        )
