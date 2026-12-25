"""Daemon request handlers for ordinary and default organization creation."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from functools import partial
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
from ..lifecycle.deletion import committed_org_deletion
from ..state import default_org_create_intent, org_create_intent, read_left_orgs


def _required_string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _display_name(value: Any) -> str:
    from .metadata import validate_name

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


_PLAIN_CREATE_ERRORS = frozenset({
    ipc_errors.ORG_ACTOR_TIMEOUT, ipc_errors.ORG_ALREADY_DELETED, "ORG_ACTION_NOT_AUTHORIZED", "ambiguous-space",
    ipc_errors.INVALID_ARGUMENT, "unknown-space",
})


def _saved_state(app: Any, org: str, space_id: str, error: Exception) -> str | None:
    """Read whether the directory space is saved; None when that cannot be said.

    Only the attached runtime is read: shutdown detaches it, and asking for one would build another.
    """
    try:
        home = Path(app.mobe_home)
        if org in read_left_orgs(home) or committed_org_deletion(home, org) is not None:
            return None
        if any(space.space_id == space_id for space in app._orgfs_runtime.facade.spaces()):
            return "saved"
        return (getattr(error, "details", None) or {}).get("commitState")
    except Exception:
        return None


@contextmanager
def _report_saved(app: Any, org: str, space_id: str, unfinished: list[bool]) -> Iterator[None]:
    """Say what is saved when an unfinished creation stops and the same call can finish it.

    The parts of one request share ``unfinished``, because the intent is cleared before the last part.
    An error without its own code may name a local path, so its text goes to the daemon log only.
    """
    unfinished.append(org_create_intent(Path(app.mobe_home), org) is not None)
    try:
        yield
    except (AssertionError, NameError, ImportError):
        raise
    except Exception as error:
        own_code = getattr(error, "code", None)
        code = str(own_code or type(error).__name__)
        repeatable = any(unfinished) and code not in _PLAIN_CREATE_ERRORS
        state = _saved_state(app, org, space_id, error) if repeatable else None
        if state is None:
            raise
        detail = str(error)
        if detail != code and not detail.startswith(f"{code}: "):
            detail = f"{code}: {detail}"
        app._log("warn", "org", "org.create.unfinished", org=org, spaceId=space_id, detail=detail)
        reason = getattr(error, "strerror", None)
        cause = detail if own_code else f"{code}: {reason}" if reason else code
        raise ipc_errors.SubmitOutcomeUnknownError(
            f"The organization {'was' if state == 'saved' else 'may have been'} saved, but creation "
            f"did not finish ({cause}). Repeat with the same spaceId, name and parent.",
            {"commitState": state},
        ) from error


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
    creating: Callable[[], AbstractContextManager[None]] = nullcontext,
) -> tuple[Any, Any | None]:
    from ..service import OrgNetworkError

    claim_op = "default" if allow_existing_default else "ordinary"
    with create_operation_lock(Path(app.mobe_home), org):
        with creating(), actors.use_org(org) as actor:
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
                with creating(), actors.use_org(target_org) as actor:
                    return actor.org_create(
                        parent=parent,
                        claimed_space_id=requested_space_id,
                        initial_name=initial_name,
                    ), None
            finally:
                if target_org != org:
                    actors.prune_if_unowned(target_org)
        if isolated_unclaimed:
            with creating(), actors.use_org(org) as actor:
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
        with creating(), actors.use_org(org) as actor:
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
        creating = partial(_report_saved, app, org, space_id, [])
        result, claim = run_off_turn_create_claim(
            app,
            actors,
            org,
            parent=parent,
            allow_existing_default=False,
            initial_name=name,
            requested_space_id=space_id,
            isolated_unclaimed=_is_isolated_unclaimed_fixture(app),
            creating=creating,
        )
        with creating():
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
