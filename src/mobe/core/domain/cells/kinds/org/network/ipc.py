"""The ``org.*`` IPC family: create/invite/join/network (§4.3).

The handlers are module-level functions over the application object
(``app``), mirroring how ``orgfs_bridge`` reaches the OrgFS facade
(``app._require_orgfs_runtime().facade``).  The forwarding seams W-C owns
— ``map_peer(peer, address)``, redial, the sidecar status — are injected
here as callbacks, never imported.

Decision record (service grant device encryption key, 2026-11-26: the published key):
- ``_build_service`` injects this device's encryption key reader.  It is the
  one construction point of the network service, so the ``org.*`` handlers,
  ``publish_self_for_app`` and the per-org actor all publish the pair and no
  caller has to remember it.  ``publish_self_for_app`` has one caller, the
  org-maintenance cadence the maintenance tick submits (never the forwarding
  cadence a join waits on, KP-370), which runs it on the first tick and whenever
  the sidecar address changes, and otherwise at most every ten seconds.
- The reader is bound to the home, the state directory, and a per-app in-memory
  ``EncryptionKeyCache`` keyed by ``(user_id, device_uid)`` so steady-state
  periodic refreshes never re-enter ``store.ensure()`` or contend on the 15 s
  store file lock, while account or device changes invalidate the cache on the
  next read.  ``publish_self_for_app`` scopes a ``single_read_pass()`` so a
  multi-org refresh resolves the key at most once across all orgs.
- An application without a state directory gets no reader.  Private state is
  where the key lives; without it the row is published without the pair, which
  is the same answer the reader gives for any missing prerequisite.
- The key is ensured at serving start by the onboarding recovery pass, not
  here: this path needs an org to publish into and a sidecar address.
- ``invalid_device_diagnostics`` is public for other modules; the underscore
  alias remains only for the org callers that still import it.

Decision record (KP-370, 2026-12-11):
- A bootstrap redial waits at most ``JOIN_REDIAL_WAIT_SECONDS`` (10 s, further
  bounded by the join budget) for the forwarding reconcile.  It is the redial's
  own limit, no longer borrowed from the membership-status sidecar budget; the
  value is unchanged because the reconcile the join waits on no longer queues
  behind the join's own org actor.

Decision record (#2625, a join outside the actor's turn, 2026-12-25):
- Every org actor builds a service per operation, also an actor that the
  maintenance created: a running join keeps its budget in its service, and a
  shared one would hand that budget to the operations beside it.
- The pause between two attempts of a join ends when the daemon stops, so a
  waiting join does not hold up the close.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from mobe.core.runtime.ports import AllLocal
from mobe.kernel import DaemonRequestError, MethodError, ipc_errors
from mobe.kernel import canonical_user_uri, normalize_agent_recipient, parse_agent_uri
from mobe.core.edge.api.ipc.params import (
    JsonObject,
    _optional_boolean,
    _optional_string_param,
    _required_string,
)
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.services.forwarding.policy import (
    REQUEST_MEMBERSHIP_WAIT_SECONDS,
    ForwardingSidecarError,
)
from mobe.core.domain.cells.kinds.org.network.directory import (
    InvalidDeviceQuarantine,
    OrgFsDirectoryStore,
)
from mobe.core.domain.cells.kinds.org.network.device_key import (
    EncryptionKeyCache,
    encryption_key_reader,
)
from mobe.core.domain.cells.kinds.org.network.create.handler import (
    claim_and_create_default_org,
    ipc_org_create,
)
from mobe.core.domain.cells.kinds.org.network.service import (
    OrgNetworkError,
    OrgNetworkService,
)
from mobe.core.domain.cells.kinds.org.network.state import (
    add_org_acl_grant,
    read_org_acl_grants,
    remove_org_acl_grant,
)
from mobe.identity import address_path
from mobe.identity import InviteError, decode_invite
from mobe.core.domain.cells.kinds.org.cell_actor import ensure_org_cell_actors
from mobe.core.domain.cells.kinds.org.network.lifecycle.binding import (
    NETWORK_STATUS_PROBE_SECONDS,
)
from mobe.core.domain.cells.kinds.org.cell_actor.sync import (
    ensure_owner_org_cell,
    lookup_owner_org_cell,
    owner_org_cell_bound,
)
from .lifecycle.registry import org_registry_changed, registry_teardown_failed, removed_human_uid

JOIN_REDIAL_WAIT_SECONDS = 10.0


def invalid_device_diagnostics(app: Any) -> InvalidDeviceQuarantine:
    """The application's one invalid-device quarantine, created on first use."""

    quarantine = getattr(app, "_org_directory_quarantine", None)
    if quarantine is None:
        quarantine = InvalidDeviceQuarantine()
        app._org_directory_quarantine = quarantine
    return quarantine


_invalid_device_diagnostics = invalid_device_diagnostics


def _encryption_key_cache(app: Any) -> EncryptionKeyCache:
    cache = getattr(app, "_device_encryption_key_cache", None)
    if cache is None:
        cache = EncryptionKeyCache()
        try:
            app._device_encryption_key_cache = cache
        except AttributeError:
            pass
    return cache


def _build_service(
    app: Any, *, membership_timeout: float | None = None
) -> OrgNetworkService:
    """Use operation budgets, optionally constrained by the caller's bound."""

    runtime = app._require_orgfs_runtime()
    fs = runtime.facade

    tailnet = getattr(app, "_tailnet_service", None)

    def network_status_probe():
        bound = NETWORK_STATUS_PROBE_SECONDS
        if membership_timeout is not None:
            bound = min(bound, membership_timeout)
        if tailnet is None:
            raise ForwardingSidecarError("Tailnet sidecar unavailable.", code="MEMBERSHIP_NOT_INITIALIZED")
        app._start_forwarding_supervisor()
        snapshot = tailnet.status(AllLocal(), deadline=bound)
        if snapshot.source == "unavailable":
            raise ForwardingSidecarError("Tailnet sidecar unavailable.", code="MEMBERSHIP_NOT_INITIALIZED")
        return snapshot

    def map_peer(peer: str, address: str) -> int | None:
        # The invite/join bootstrap connects a peer by assigning it a
        # fixed slot (the only dialing shape; design §5): start the
        # sidecar, then bind the slot.  The address is the peer's Tailcat
        # address, which only the org directory holds.
        from mobe.core.edge.services.forwarding.slots import bind_peer_slot

        app._start_forwarding_supervisor()
        supervisor = getattr(app, "_forwarding_supervisor", None)
        if supervisor is None:
            raise OrgNetworkError(
                "FORWARDING_UNAVAILABLE", "forwarding sidecar is not configured"
            )
        timeout = service._join_budget.remaining("map-peer") if service._join_budget is not None else None
        result = bind_peer_slot(app, peer, address, timeout=timeout)
        if service._join_budget is not None:
            service._join_budget.remaining("map-peer")
        return result

    def unmap_peer(peer: str) -> None:
        # Unlike map_peer this never *starts* the sidecar: a daemon whose
        # forwarding is down has nothing mapped to undo.  Releasing the
        # slot (unmap + free) keeps the pool reusable.
        from mobe.core.edge.services.forwarding.slots import unbind_peer_slot

        supervisor = getattr(app, "_forwarding_supervisor", None)
        if supervisor is None:
            return
        unbind_peer_slot(app, peer)

    def request_redial() -> None:
        # Bootstrap steps need the redial done before the next step, but it
        # runs on the single-owner cadence, bounded, never on this thread.
        try:
            timeout = JOIN_REDIAL_WAIT_SECONDS
            if service._join_budget is not None:
                timeout = service._join_budget.remaining("redial", timeout)
            app._await_forwarding_reconcile("org-join", timeout=timeout)
        except ForwardingSidecarError as error:
            if service._join_budget is not None:
                service._join_budget.remaining("redial")
            raise OrgNetworkError(error.code, str(error), error.details) from error

    def pause_join(seconds: float) -> None:
        stopping = getattr(app, "stop_event", None)
        if stopping is None:
            time.sleep(seconds)
        elif stopping.wait(seconds):
            raise OrgNetworkError("unavailable", "the daemon is stopping; the join was not finished")

    def read_own_address() -> str | None:
        try:
            return (
                address_path(Path(app.mobe_home)).read_text("utf-8").strip() or None
            )
        except OSError:
            return None

    def derive_client_key(server_public: str) -> str:
        app._start_forwarding_supervisor()
        supervisor = getattr(app, "_forwarding_supervisor", None)
        if supervisor is None:
            raise OrgNetworkError(
                "CLIENT_KEY_DERIVATION_UNAVAILABLE",
                "forwarding sidecar is not configured",
            )
        return supervisor.derive_client_key(server_public)

    def local_server_public() -> str | None:
        supervisor = getattr(app, "_forwarding_supervisor", None)
        backend = supervisor.endpoints() if supervisor is not None else None
        value = (
            getattr(backend.controller, "server_public", None)
            if backend is not None
            else None
        )
        return value if isinstance(value, str) and value else None

    def ensure_owner_cell(org: str, space_id: str):
        cell = ensure_owner_org_cell(app, org=org, space_id=space_id)
        return cell.params if cell is not None else None

    def owner_cell_roster(org: str):
        cell = lookup_owner_org_cell(app, org=org)
        if cell is None:
            return None
        params = cell.params.get("org.members")
        return params if isinstance(params, dict) else None

    def owner_cell_binding(org: str):
        cell = lookup_owner_org_cell(app, org=org)
        if cell is None:
            return None
        return {
            "parent": cell.param("org.parent"),
            "tailnet": cell.param("org.tailnet"),
            "directorySpace": cell.param("org.directorySpace"),
        }

    def org_cell_bound(org: str, space_id: str) -> bool | None:
        try:
            return owner_org_cell_bound(app, org=org, space_id=space_id)
        except Exception:  # noqa: BLE001 - an unreadable cell runtime degrades to unknown
            return None

    state_dir = getattr(app, "state_dir", None)
    service = OrgNetworkService(
        attach=app._attach_org_peers,
        removals=app._removal_journal(Path(app.mobe_home), tailnet) if tailnet is not None else None,
        fs=fs,
        home=Path(app.mobe_home),
        node_id=app.node_id,
        owner=str(app.owner),
        store=OrgFsDirectoryStore(
            fs,
            invalid_devices=invalid_device_diagnostics(app),
            logger=lambda level, domain, event, **fields: app._log(
                level, domain, event, **fields
            ),
        ),
        encryption_key=(
            None
            if state_dir is None
            else encryption_key_reader(
                home=Path(app.mobe_home),
                state_dir=Path(state_dir),
                cache=_encryption_key_cache(app),
            )
        ),
        map_peer=map_peer,
        unmap_peer=unmap_peer,
        derive_client_key=derive_client_key,
        local_server_public=local_server_public,
        request_redial=request_redial,
        sleep=pause_join,
        read_own_address=read_own_address,
        forwarding_status=lambda: app._forwarding_status_json(),
        tailnet=tailnet,
        start_tailnet=getattr(app, "_start_forwarding_supervisor", None),
        membership_timeout=membership_timeout,
        network_probe=network_status_probe,
        ensure_owner_cell=ensure_owner_cell,
        owner_cell_roster=owner_cell_roster,
        org_cell_bound=org_cell_bound,
        owner_cell_binding=owner_cell_binding,
        discard_member_replicas=getattr(runtime, "discard_member_replicas", None),
        agent_cell_departure=getattr(app, "_agent_cell_departure", None),
        detach_zenoh=getattr(app, "_detach_zenoh_tailnet", None),
        run_detach=getattr(app, "_run_forwarding_detach", None),
        request_mailbox_ports=getattr(app, "_request_mailbox_ports", None),
        deployed_issuer=lambda: getattr(app, "user_issuer", None),
        on_request_policy_changed=getattr(app, "_on_org_request_policy_changed", None),
        network_isolated=bool(getattr(app, "network_isolated", False)),
        logger=lambda level, domain, event, **fields: app._log(
            level, domain, event, **fields
        ),
    )
    return service


def _request_service(app: Any) -> OrgNetworkService:
    """The service for an IPC request: sidecar waits bounded under the CLI roundtrip."""

    return _build_service(app)


def _org_actors(app: Any):
    return ensure_org_cell_actors(app, service_factory=lambda: _request_service(app))


def _org_from_link(link: str) -> str | None:
    try:
        return decode_invite(link).org
    except (InviteError, ValueError):
        return None


def _declared_error_data(
    code: str, data: dict[str, Any] | None, declared_errors: tuple[MethodError, ...],
) -> dict[str, Any] | None:
    declared = next((item for item in declared_errors if item.code == code), None)
    if declared is None or data is None:
        return data
    if declared.data_schema is None:
        return None
    fields = declared.data_schema["properties"]
    return {key: value for key, value in data.items() if key in fields}


def _translate(
    error: BaseException, *, declared_errors: tuple[MethodError, ...] = (),
) -> DaemonRequestError:
    if isinstance(error, OrgFsError):
        data = _declared_error_data(error.code, error.details, declared_errors)
        return DaemonRequestError(error.code, str(error), data)
    if isinstance(error, InviteError):
        return DaemonRequestError(error.code, str(error))
    if isinstance(error, OrgNetworkError) and error.code == ipc_errors.ORG_ACTOR_TIMEOUT:
        return DaemonRequestError(
            error.code,
            "the organization actor did not respond in time; the operation outcome is unknown",
            {"timeoutSeconds": error.details.get("timeoutSeconds")},
        )
    if isinstance(error, (OrgNetworkError, ForwardingSidecarError)):
        data = _declared_error_data(error.code, error.details or None, declared_errors)
        return DaemonRequestError(error.code, str(error), data)
    if isinstance(error, ValueError):
        return DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error))
    return DaemonRequestError("ORG_NETWORK_ERROR", str(error))


def ipc_org_repair(app: Any, params: JsonObject) -> dict:
    org_value = params.get("org")
    org = None if org_value is None else _required_string(org_value, "org")
    apply = _optional_boolean(params.get("apply"), "apply") or False
    actors = _org_actors(app)
    try:
        if org is not None:
            with actors.use_org(org) as actor:
                return actor.org_repair(apply=apply)
        service = _request_service(app)
        candidates = service.repair_candidates()
        repaired: list[dict[str, Any]] = []
        if apply:
            for candidate in candidates:
                if candidate["repairable"]:
                    with actors.use_org(str(candidate["org"])) as actor:
                        result = actor.org_repair(apply=True)
                    repaired.extend(result.get("repaired", []))
        return {"apply": apply, "candidates": candidates, "repaired": repaired}
    except OrgFsError as error:
        raise _translate(error) from error
    except (InviteError, OrgNetworkError, ValueError) as error:
        raise _translate(error) from error
    finally:
        if org is not None:
            actors.prune_if_unowned(org)


def ipc_org_invite(app: Any, params: JsonObject) -> dict:
    if params.keys() - {"org", "verifyAccount"} or type(params.get("verifyAccount", False)) is not bool:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "org.invite accepts org and optional verifyAccount")
    from .authorities.status import with_notices

    org = _required_string(params.get("org"), "org")
    if params.get("verifyAccount"):
        from .request.operations.account_invite import issue_for_account

        issued = _access_changed(app, "org-invite", issue_for_account(app, org), org=org)
        return with_notices(app, _request_service, issued, [org])
    actors = _org_actors(app)
    try:
        with actors.use_org(org) as actor:
            result = actor.org_invite()
        return with_notices(app, _request_service, _access_changed(app, "org-invite", result, org=org), [org])
    except OrgFsError as error:
        raise _translate(error) from error
    except (InviteError, OrgNetworkError, ValueError) as error:
        raise _translate(error) from error
    finally:
        actors.prune_if_unowned(org)


def _join_and_settle(app: Any, link: str) -> dict:
    """One join: the org service and the reconcile request."""

    org = _org_from_link(link)
    actors = _org_actors(app)
    try:
        if org is not None:
            with actors.use_org(org) as actor:
                result = actor.org_join(link)
        else:
            service = _request_service(app)
            result = service.join(link)
        settled = _access_changed(app, "org-join", result, org=result.get("org"))
        org_registry_changed(app, "join", result)
        return settled
    finally:
        if org is not None:
            actors.prune_if_unowned(org)


def _join_with_errors(app: Any, link: str, *, declared_errors: tuple[MethodError, ...]) -> dict:
    try:
        return _join_and_settle(app, link)
    except (OrgFsError, ForwardingSidecarError, InviteError, OrgNetworkError, ValueError) as error:
        raise _translate(error, declared_errors=declared_errors) from error


def ipc_checked_invite(app, params, *, confirm):
    from .preview.session import _invalid, _unavailable, preview, take

    try:
        service = _request_service(app)
        if not confirm:
            return preview(app, service, params)
        checked = take(app, service, params)
    except DaemonRequestError:
        raise
    except (KeyError, TypeError, ValueError):
        raise _invalid() from None
    except (OSError, RuntimeError) as error:
        if getattr(error, "code", "") in {
            "INVITE_INVALID", "INVITE_EXPIRED", "INVITE_CONSUMED", "MEMBER_CONFLICT",
            "MEMBER_REVOKED", "AUTHORITY_PIN_MISMATCH", ipc_errors.IDENTITY_CONFLICT,
        }:
            raise _invalid() from None
        raise _unavailable() from None
    org = checked.link.org
    actors = _org_actors(app)
    try:
        with actors.use_org(org) as actor:
            result = actor.org_confirm_join(app, checked)
        if result.get("spaceId") != checked.link.space_id or result.get("org") != org:
            raise ValueError("Mismatched result.")
        settled = _access_changed(app, "org-join", result, org=org)
        org_registry_changed(app, "join", result)
        return settled
    except DaemonRequestError as error:
        if error.code == "INVITE_INVALID":
            raise _invalid() from None
        raise _unavailable() from None
    except OrgNetworkError as error:
        if error.code == "INVITE_WITHDRAWN":
            raise DaemonRequestError(error.code, str(error)) from error
        raise _unavailable() from None
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        raise _unavailable() from None
    finally:
        actors.prune_if_unowned(org)


def ipc_org_join(
    app: Any, params: JsonObject, *, declared_errors: tuple[MethodError, ...] = (),
    deadline_seconds: int | None = None,
) -> dict:
    """Resolve verified invitations before joining with the bound credential."""
    from .request.invitations import is_account_invitation

    link = _required_string(params.get("link"), "link")
    if is_account_invitation(link):
        port = getattr(app, "org_request_admission", None)
        if port is None or deadline_seconds is None:
            raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "Invitation service unavailable.")
        return port.accept_invitation(
            link, deadline_seconds=deadline_seconds, declared_errors=declared_errors,
        )
    return _join_with_errors(app, link, declared_errors=declared_errors)


def ipc_org_leave(app: Any, params: JsonObject) -> dict:
    org = _required_string(params.get("org"), "org")
    actors = _org_actors(app)
    complete = False
    try:
        with actors.use_org(org) as actor:
            result = actor.org_leave(
                confirmed=_optional_boolean(params.get('confirmed'), 'confirmed') or False,
                operation_id=params.get('operationId'),
                device_ids=params.get('deviceIds'),
            )
            complete = result.get("phase") == "complete"
            if complete:
                with actors.retire_after_leave(actor):
                    settled = _access_changed(app, "org-leave", result, org=org)
        if complete:
            org_registry_changed(app, "leave", settled)
            return settled
        return _access_changed(app, "org-leave", result, org=org)
    except OrgFsError as error:
        raise _translate(error) from error
    except (InviteError, OrgNetworkError, ValueError) as error:
        raise _translate(error) from error
    finally:
        if not complete:
            actors.prune_if_unowned(org)


def ipc_org_remove(app: Any, params: JsonObject) -> dict:
    org = _required_string(params.get("org"), "org")
    user = _required_string(params.get("user"), "user")
    actors = _org_actors(app)
    try:
        target = removed_human_uid(app, org, user) if params.get("confirmed") else None
        with actors.use_org(org) as actor:
            result = actor.org_remove(
                user,
                confirmed=_optional_boolean(params.get('confirmed'), 'confirmed') or False,
                operation_id=params.get('operationId'),
                device_ids=params.get('deviceIds'),
            )
        settled = _access_changed(app, "org-remove", result, org=org, user=user)
        org_registry_changed(app, "remove", result, target=target)
        return settled
    except OrgFsError as error:
        raise _translate(error) from error
    except (InviteError, OrgNetworkError, ValueError) as error:
        raise _translate(error) from error
    finally:
        actors.prune_if_unowned(org)


def ipc_org_delete(app: Any, params: JsonObject) -> dict:
    org = _required_string(params.get("org"), "org")
    actors = _org_actors(app)
    try:
        with actors.use_org(org) as actor:
            result = actor.org_delete(
                confirmed=_optional_boolean(params.get('confirmed'), 'confirmed') or False,
                operation_id=_optional_string_param(params.get('operationId'), 'operationId'),
            )
        complete = result.get("phase") == "complete"
        try:
            settled = _access_changed(app, "org-delete", result, org=org)
            org_registry_changed(app, "delete", result)
            if complete and app.mobe_home is not None:
                from .request.invitations.upkeep import mailbox_close_pending

                if mailbox_close_pending(Path(app.mobe_home), result["spaceId"]):
                    settled = {**settled, "mailboxClosePending": True}
            return settled
        finally:
            if complete:
                from .request.worker import OrgRequestMailboxWorker

                worker = getattr(app, "_org_request_mailbox_worker", None)
                if isinstance(worker, OrgRequestMailboxWorker):
                    worker.wake_upkeep()
    except OrgFsError as error:
        registry_teardown_failed(app, org, params)
        raise _translate(error) from error
    except (OrgNetworkError, ForwardingSidecarError) as error:
        registry_teardown_failed(app, org, params)
        if isinstance(error, OrgNetworkError) and error.code == ipc_errors.ORG_ACTOR_TIMEOUT:
            raise _translate(error) from error
        raise DaemonRequestError(error.code, str(error)) from error
    except (InviteError, ValueError) as error:
        raise _translate(error) from error
    finally:
        actors.prune_if_unowned(org)


def ipc_org_list(app: Any, params: JsonObject) -> dict:
    try:
        from .authorities.status import annotate_list

        service = _request_service(app)
        result = service.list()
        annotate_list(app, result)
        _org_actors(app).reconcile()
        return result
    except OrgFsError as error:
        raise _translate(error) from error
    except (InviteError, OrgNetworkError, ValueError) as error:
        raise _translate(error) from error


def ipc_org_network(app: Any, params: JsonObject) -> dict:
    if 'peerKey' in params:
        key = _required_string(params['peerKey'], 'peerKey')
        tailnet = getattr(app, "_tailnet_service", None)
        if tailnet is None:
            return {'owner': None}
        return {'owner': tailnet.owner_for_key(key, deadline=REQUEST_MEMBERSHIP_WAIT_SECONDS)}
    org = params.get("org")
    if org is not None and not isinstance(org, str):
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT, "org must be a string when present"
        )
    actors = _org_actors(app) if org is not None else None
    try:
        if org is not None and actors is not None:
            result = actors.read_network(org)
        else:
            result = _request_service(app).network(org)
        from .authorities.status import annotate_network, with_notices

        annotate_network(app, result, org)
        result = with_notices(app, _request_service, result, result.get("orgs", ()))
    except OrgFsError as error:
        raise _translate(error) from error
    except (InviteError, OrgNetworkError, ValueError) as error:
        raise _translate(error) from error
    return result


# -- org.acl.*: owner-node entry authorizations (design §8 ruling 3) ---------
#
# The grants feed the ACL-space entry gate in ``orgfs_bridge``.  They live in
# the owner node's local state only — never in orgfs, never synchronized —
# because the gate itself exists only where the writes can be authored.


def _org_acl_entry_or_forbidden(
    app: Any, params: JsonObject, *, method: str, trusted_origin: str | None
) -> None:
    """Only the owner's terminal manages grants."""

    entry = app._org_acl_entry_caller(
        params, method=method, trusted_origin=trusted_origin
    )
    if entry is not None and entry[0] == "terminal":
        return
    raise DaemonRequestError(
        ipc_errors.ORG_ACL_GRANT_FORBIDDEN,
        f"{method} is available only to the owner's terminal",
        {"method": method} | ({"caller": entry[1]} if entry is not None else {}),
    )


def _org_acl_owner_space(app: Any, org: str) -> None:
    """The org must exist here and this daemon's owner must own it."""

    try:
        space = _request_service(app)._require_space(org)
    except (OrgFsError, ValueError) as error:
        raise _translate(error) from error
    author = (
        app.owner
        if str(app.owner).startswith("user:")
        else canonical_user_uri(app.owner)
    )
    if space.owner != author:
        raise DaemonRequestError(
            ipc_errors.ORG_ACL_GRANT_FORBIDDEN,
            f"ACL entry grants live on the owner node; this node does not own {org}",
            {"org": org, "reason": "not-owner-node"},
        )


def _org_acl_owned_agent(app: Any, value: str) -> str:
    """Resolve a grantee to an agent this daemon runs for its own owner.

    The daemon's registration is the authority: a short name must resolve in
    the local alias table, and a canonical URI must name this owner, this
    node, and a registered local agent — anything else is not "an agent of
    the owner's own" and cannot be granted.
    """

    not_owned = DaemonRequestError(
        ipc_errors.ORG_ACL_GRANT_NOT_OWNED,
        f"{value!r} is not an agent registered to this node's owner",
        {"agent": value},
    )
    normalized = normalize_agent_recipient(value)
    if ":" not in normalized:
        resolved = app._resolve_agent_alias(normalized)
        if resolved == normalized:
            raise not_owned
        normalized = resolved
    parsed = parse_agent_uri(normalized)
    if parsed is None:
        raise not_owned
    owner, machine, short = parsed
    if owner != app.owner or machine != app.node_id:
        raise not_owned
    if app._resolve_agent_alias(short) != normalized:
        raise not_owned
    return normalized


def _refuse_user_agent_grantee(app: Any, agent: str, verb: str) -> None:
    """USER_AGENT_IMMUTABLE when *agent* is the owner's user agent (UA1g).

    Only a grant is refused: a revoke must still remove a grant an older
    build wrote for the user agent, and removing one grants nothing.
    """

    from mobe.core.domain.cells.user_agent.naming import refuse_user_agent_target

    refuse_user_agent_target(getattr(app, "agents", None), agent, verb)


def ipc_org_acl_grant(
    app: Any, params: JsonObject, trusted_origin: str | None = None
) -> dict:
    org = _required_string(params.get("org"), "org")
    _org_acl_entry_or_forbidden(
        app, params, method="org.acl.grant", trusted_origin=trusted_origin
    )
    _org_acl_owner_space(app, org)
    agent = _org_acl_owned_agent(app, _required_string(params.get("agent"), "agent"))
    _refuse_user_agent_grantee(app, agent, "grant org ACL entry to")
    now_ms = int(time.time() * 1000)
    until_ms = params.get("untilMs")
    if until_ms is not None:
        if isinstance(until_ms, bool) or not isinstance(until_ms, int):
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT, "untilMs must be an integer"
            )
        if until_ms <= now_ms:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                "untilMs must be in the future",
                {"untilMs": until_ms, "nowMs": now_ms},
            )
    entry = add_org_acl_grant(
        Path(app.mobe_home),
        org,
        agent,
        granted_at_ms=now_ms,
        until_ms=until_ms,
    )
    app._log("info", "org", "org.acl.grant", org=org, agent=agent, untilMs=until_ms)
    return {"org": org, "agent": agent, **entry}


def ipc_org_acl_revoke(
    app: Any, params: JsonObject, trusted_origin: str | None = None
) -> dict:
    org = _required_string(params.get("org"), "org")
    agent = _required_string(params.get("agent"), "agent")
    _org_acl_entry_or_forbidden(
        app, params, method="org.acl.revoke", trusted_origin=trusted_origin
    )
    _org_acl_owner_space(app, org)
    # Revoke takes the grant's own spelling: resolve when it is a live local
    # agent, else fall back to the literal so a grant for a since-removed
    # agent can still be revoked.
    try:
        agent = _org_acl_owned_agent(app, agent)
    except DaemonRequestError:
        pass
    revoked = remove_org_acl_grant(Path(app.mobe_home), org, agent)
    app._log("info", "org", "org.acl.revoke", org=org, agent=agent, revoked=revoked)
    return {"org": org, "agent": agent, "revoked": revoked}


def ipc_org_acl_ls(
    app: Any, params: JsonObject, trusted_origin: str | None = None
) -> dict:
    org = _required_string(params.get("org"), "org")
    _org_acl_entry_or_forbidden(
        app, params, method="org.acl.ls", trusted_origin=trusted_origin
    )
    _org_acl_owner_space(app, org)
    now_ms = int(time.time() * 1000)
    grants = read_org_acl_grants(Path(app.mobe_home), now_ms=now_ms).get(org, {})
    return {
        "org": org,
        "grants": [
            {"agent": agent, **entry} for agent, entry in sorted(grants.items())
        ],
    }


def publish_self_for_app(app: Any) -> dict:
    """Best-effort ``publish_self`` for startup/reconcile wiring (§4.3).

    Never raises: a daemon start must not depend on the org directory, and
    the refresh path simply retries on the next tick.
    """

    try:
        with _encryption_key_cache(app).single_read_pass():
            service = _build_service(app)
            actors = ensure_org_cell_actors(app, service_factory=lambda: _build_service(app))
            orgs = service._orgs()
            if (
                isinstance(service, OrgNetworkService)
                and type(service).publish_self is OrgNetworkService.publish_self
            ):
                published: list[str] = []
                skipped: list[dict[str, str]] = []
                errors: list[dict[str, str]] = []
                for org in orgs:
                    try:
                        with actors.use_org(org) as actor:
                            if actor.org_publish_self():
                                published.append(org)
                    except OrgNetworkError as error:
                        skipped.append({"org": org, "reason": error.code})
                    except Exception as error:  # noqa: BLE001 - per-org failure must not mask others
                        errors.append(
                            {
                                "org": org,
                                "code": getattr(error, "code", "PUBLISH_FAILED"),
                                "errorType": type(error).__name__,
                            }
                        )
                    finally:
                        actors.prune_if_unowned(org)
                if published or skipped or errors:
                    app._log(
                        "info",
                        "org",
                        "org.publish_self",
                        published=published,
                        skipped=skipped,
                    )
                outcome: dict[str, Any] = {
                    "published": published,
                    "skipped": skipped,
                    "errors": errors,
                }
            else:
                outcome = service.publish_self()
        from mobe.core.domain.cells.kinds.org.network.grant_roots import ensure_owner_roots_for_app

        ensure_owner_roots_for_app(app, orgs)
        from mobe.core.domain.cells.kinds.org.network.member_agents import publish_for_app

        inventory = publish_for_app(app, orgs)
        outcome["errors"].extend(inventory["errors"])
        return outcome
    except Exception as error:  # noqa: BLE001 - startup must not depend on it
        try:
            app._log("warn", "org", "org.publish_self.failed", detail=str(error))
        except Exception:  # noqa: BLE001 - logging must never mask the tick
            pass
        return {"published": [], "skipped": [], 'errors': [{'code': getattr(error, 'code', 'PUBLISH_FAILED'), 'errorType': type(error).__name__}]}


def process_leave_requests_for_app(app: Any) -> dict:
    """Best-effort owner/admin reconcile of pending leave requests (§4.3).

    Never raises; a node that is not owner/admin of an org simply skips it.
    """

    try:
        service = _build_service(app)
        actors = ensure_org_cell_actors(app, service_factory=lambda: _build_service(app))
        actors.reconcile()
        service.reconcile_authorities()
        processed: list[dict[str, Any]] = []
        skipped: list[str] = []
        for org in service.leave_request_orgs():
            with actors.use_org(org) as actor:
                result = actor.org_process_leave_requests()
            processed.extend(result.get("processed", []))
            skipped.extend(result.get("skipped", []))
            actors.prune_if_unowned(org)
        return {"processed": processed, "skipped": skipped}
    except Exception as error:  # noqa: BLE001 - the reconcile tick must survive
        try:
            app._log("warn", "org", "org.leave_requests.failed", detail=str(error))
        except Exception:  # noqa: BLE001 - logging must never mask the tick
            pass
        return {"processed": [], "skipped": []}


def directory_peers_for_app(
    app: Any, *, exclude_tailnet_id: str | None = None
) -> dict[str, str]:
    """Compatibility call name; candidates come exclusively from the sidecar."""
    tailnet = getattr(app, "_tailnet_service", None)
    if tailnet is None:
        return {}
    return tailnet.candidates(
        exclude_tailnet_id=exclude_tailnet_id,
        best_effort=True,
    )


def _access_changed(app: Any, reason: str, result: Any, **fields: Any) -> Any:
    """Schedule forwarding reconciliation through the daemon request owner."""

    request = getattr(app, "_request_forwarding_reconcile", None)
    if callable(request):
        request(reason, **fields)
    else:
        log = getattr(app, "_log", None)
        if callable(log):
            log("warn", "org", "org.reconcile.unscheduled", reason=reason, **fields)
    return result


__all__ = [
    "claim_and_create_default_org",
    "directory_peers_for_app",
    "invalid_device_diagnostics",
    "ipc_org_acl_grant",
    "ipc_org_acl_ls",
    "ipc_org_acl_revoke",
    "ipc_org_create",
    "ipc_org_delete",
    "ipc_org_invite",
    "ipc_org_join",
    "ipc_org_leave",
    "ipc_org_list",
    "ipc_org_network",
    "ipc_org_remove",
    "ipc_org_repair",
    "publish_self_for_app",
]
