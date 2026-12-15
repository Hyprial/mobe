"""Daemon request handlers for ordinary and default organization creation."""

from __future__ import annotations

from pathlib import Path
from typing import Any
import uuid

from mobe.identity import bind_default_claim, bind_group_claim
from mobe.kernel import DaemonRequestError, ipc_errors

from .claim import (
    CreateClaimFailed,
    DefaultOrgClaimOutcome,
    create_operation_lock,
    execute_create_claim,
)
from .metadata import org_key_for_space_id
from ..state import default_org_create_intent, org_create_intent


def _required_string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _display_name(value: Any) -> str:
    from mobe.core.domain.cells.kinds.org.network.rename import validate_name

    return validate_name(_required_string(value, "name"))


def _parent_key(value: Any) -> str | None:
    if value is None:
        return None
    parent = _required_string(value, "parent")
    if not parent.startswith("group-"):
        raise ValueError("parent must be a group-<UUID> organization ID")
    org_key_for_space_id(parent.removeprefix("group-"))
    return parent


def _is_isolated_unclaimed_fixture(app: Any) -> bool:
    if getattr(app, "_org_registry_claim_required", False) is True:
        return False
    if getattr(app, "_org_registry_claim_port", None) is not None:
        return False
    if type(app).__name__ == "DaemonApplication":
        return False
    if hasattr(app, "org_request_admission"):
        return False
    return True


def _resolve_registry_claim_port(app: Any, explicit: Any | None = None) -> Any | None:
    if explicit is not None:
        return explicit
    injected = getattr(app, "_org_registry_claim_port", None)
    if injected is not None:
        return injected
    if not getattr(app, "user_issuer", ""):
        return None
    admission = getattr(app, "org_request_admission", None)
    if admission is None or not callable(getattr(admission, "org_registry_claim", None)):
        return None
    try:
        return admission.org_registry_claim()
    except DaemonRequestError as error:
        from ..service import OrgNetworkError

        raise OrgNetworkError("ORG_ACTION_NOT_AUTHORIZED", str(error)) from None


def run_off_turn_create_claim(
    app: Any,
    actors: Any,
    org: str,
    *,
    parent: str | None,
    allow_existing_default: bool,
    initial_name: str,
    requested_space_id: str,
    isolated_unclaimed: bool = False,
    explicit_port: Any | None = None,
    timeout: float | None = None,
    verified_default_org_id: str | None = None,
) -> tuple[Any, Any | None]:
    from ..service import OrgNetworkError

    claim_op = "default" if allow_existing_default else "ordinary"
    with create_operation_lock(Path(app.mobe_home), org):
        with actors.use_org(org) as actor:
            plan = actor.org_create_prepare(
                parent=parent,
                reserve_uuid=True,
                claim_op=claim_op,
                verified_default_org_id=verified_default_org_id,
                initial_name=initial_name,
                requested_space_id=requested_space_id,
            )
        if not plan.needs_claim:
            target_org = plan.resolved_org or org
            try:
                with actors.use_org(target_org) as actor:
                    return actor.org_create(
                        parent=parent,
                        claimed_space_id=requested_space_id,
                        initial_name=initial_name,
                    ), None
            finally:
                if target_org != org:
                    actors.prune_if_unowned(target_org)
        if isolated_unclaimed:
            with actors.use_org(org) as actor:
                return actor.org_create(
                    parent=parent,
                    claimed_space_id=requested_space_id,
                    initial_name=initial_name,
                ), None
        isolated = bool(getattr(app, "network_isolated", False))
        try:
            port = None if isolated else _resolve_registry_claim_port(app, explicit_port)
        except OrgNetworkError:
            if not plan.resumed_intent:
                with actors.use_org(org) as actor:
                    actor.org_create_abort_unallocated(plan.candidate_space_id)
            raise
        if port is None and not isolated:
            if not plan.resumed_intent:
                with actors.use_org(org) as actor:
                    actor.org_create_abort_unallocated(plan.candidate_space_id)
            raise OrgNetworkError("ORG_ACTION_NOT_AUTHORIZED", "organization registry claim port is required")
        claim_fn = None if port is None else (
            bind_default_claim(port, timeout=timeout)
            if allow_existing_default
            else bind_group_claim(port, timeout=timeout)
        )
        try:
            claim_result = execute_create_claim(
                claim_fn,
                plan,
                allow_existing_default=allow_existing_default,
                network_isolated=isolated,
                default_discovery=allow_existing_default,
            )
        except CreateClaimFailed as failure:
            if failure.clear_intent:
                with actors.use_org(org) as actor:
                    actor.org_create_abort_unallocated(plan.candidate_space_id)
            raise failure.error from None
        if claim_result.outcome == "default_exists":
            with actors.use_org(org) as actor:
                actor.org_create_abort_unallocated(plan.candidate_space_id)
            return None, claim_result
        with actors.use_org(org) as actor:
            return actor.org_create(
                parent=parent,
                claimed_space_id=plan.candidate_space_id,
                initial_name=initial_name,
            ), claim_result


def ipc_org_create(app: Any, params: dict[str, Any]) -> dict:
    from .. import ipc

    if params.keys() - {"name", "spaceId", "parent"}:
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            "org.create accepts only name, spaceId, and optional parent",
        )
    actors = None
    org = None
    try:
        name = _display_name(params.get("name"))
        space_id = _required_string(params.get("spaceId"), "spaceId")
        org = org_key_for_space_id(space_id)
        parent = _parent_key(params.get("parent"))
        actors = ipc._org_actors(app)
        result, claim = run_off_turn_create_claim(
            app,
            actors,
            org,
            parent=parent,
            allow_existing_default=False,
            initial_name=name,
            requested_space_id=space_id,
            isolated_unclaimed=_is_isolated_unclaimed_fixture(app),
        )
        settled = ipc._access_changed(app, "org-create", result, org=org)
        if claim is not None:
            ipc.org_registry_changed(app, "create", result)
        return settled
    except ipc.OrgFsError as error:
        raise ipc._translate(error) from error
    except (ipc.InviteError, ipc.OrgNetworkError, ValueError) as error:
        raise ipc._translate(error) from error
    finally:
        if actors is not None and org is not None:
            actors.prune_if_unowned(org)


def claim_and_create_default_org(
    app: Any,
    name: str,
    *,
    registry_claim: Any | None = None,
    timeout: float | None = None,
    verified_default_org_id: str | None = None,
) -> DefaultOrgClaimOutcome:
    from .. import ipc

    actors = None
    org = None
    try:
        org_name = _display_name(name)
        pending = None
        if verified_default_org_id is None:
            pending = default_org_create_intent(
                Path(app.mobe_home),
                owner=str(app.owner),
                node_id=str(app.node_id),
            )
        if pending is not None:
            pending_org, pending_record = pending
            space_id = str(pending_record["directorySpaceId"])
            org = org_key_for_space_id(space_id)
            if pending_org != org:
                raise ValueError("pending default organization intent has a mismatched directory key")
        else:
            space_id = verified_default_org_id or str(uuid.uuid4())
            org = org_key_for_space_id(space_id)
            pending_record = org_create_intent(Path(app.mobe_home), org)
            if (
                pending_record is not None
                and pending_record.get("claimOp") == "default"
                and pending_record.get("directorySpaceId") == space_id
            ):
                pending = (org, pending_record)
        if pending is not None:
            initial = pending[1].get("initialName")
            if isinstance(initial, str):
                org_name = initial
        actors = ipc._org_actors(app)
        result, claim_result = run_off_turn_create_claim(
            app,
            actors,
            org,
            parent=None,
            allow_existing_default=True,
            initial_name=org_name,
            requested_space_id=space_id,
            explicit_port=registry_claim,
            timeout=timeout,
            verified_default_org_id=verified_default_org_id,
        )
        if result is None:
            assert claim_result is not None
            return DefaultOrgClaimOutcome(
                status="existing_default",
                org_id=claim_result.org.org_id,
                created=None,
                winning_org=claim_result.org,
            )
        settled = ipc._access_changed(app, "org-create", result, org=org)
        return DefaultOrgClaimOutcome(
            status="created",
            org_id=str(settled["spaceId"]),
            created=settled,
            winning_org=None if claim_result is None else claim_result.org,
        )
    except ipc.OrgFsError as error:
        raise ipc._translate(error) from error
    except (ipc.InviteError, ipc.OrgNetworkError, ValueError) as error:
        raise ipc._translate(error) from error
    finally:
        if actors is not None and org is not None:
            actors.prune_if_unowned(org)


__all__ = [
    "claim_and_create_default_org",
    "ipc_org_create",
    "run_off_turn_create_claim",
]
