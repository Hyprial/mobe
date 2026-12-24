# Decision record (UUID addressing lane C, 2026-11-03):
# - ``deviceUid`` is an additive output field (ruling: devices only gain
#   output fields, their routing keys do not change).  The ``org network``
#   self block always names the local uid.
# - The published directory row carries it only once id-form minting is on:
#   an older reader rejects a device row with an unknown key, so the switch
#   keeps today's published document byte-identical until the flip.
# - A member writes only its own device row (the owner check is the caller's
#   half of "member 只能写自己的设备记录"); anything beyond that needs the
#   directory-wide write grant.
# - Service grant device encryption key (2026-11-26): the row also carries this
#   device's published encryption key; the decisions live in
#   ``network/device_key``.  Whether the device may write its row in an org is
#   settled before the key is read.
# - Join landing page retired (owner 2026-12-08): ``org.invite`` answers
#   ``link`` and ``command`` with the ``mobe://join#v2.<p>`` deep link and no
#   longer reads the profile.  ``deepLink`` stays, equal to ``link``; removing
#   it is a separate contract decision.
# - Org network membership slice 4 (2026-12-11): ``process_leave_requests``
#   completes admitted root-org leave records directly via ``RemovalJournal``
#   (``reason='self-leave'``) and resumes any interrupted ``self-leave``
#   journals on the next sweep once OrgFS has hidden the member's leave row.
"""Org lifecycle and network views over OrgFS with injected transport hooks."""

from __future__ import annotations

import hashlib
import secrets
import time
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFs, OrgFsError
from mobe.core.domain.cells.kinds.org.network.binding import (
    await_org_join_bodies,
    find_org_space,
    require_org_acl_space,
    require_org_space,
    resolve_org_acl_space,
    store_org_invite,
)
from mobe.core.domain.cells.kinds.org.network.create import (
    CreateClaimPlan,
    abort_unallocated_create_intent,
    prepare_create_claim,
    repair_candidates,
    run_org_create,
    serialized_create,
)
from mobe.core.domain.cells.kinds.org.network.create.sub_org import (
    list_orgs_payload,
    sub_org_binding,
    verify_sub_org_join_link,
    walk_parent_chain,
)
from mobe.core.domain.cells.kinds.org.network.device_key import published_pair
from mobe.core.domain.cells.kinds.org.network.directory import (
    InvalidDeviceQuarantine,
    OrgFsDirectoryStore,
    leave_request_admitted,
)
from mobe.core.domain.cells.kinds.org.network.join import JoinAttempt, execute_join
from mobe.core.domain.cells.kinds.org.network.policy import OrgFsDerivedPolicy
from mobe.core.domain.cells.kinds.org.network.state import (
    read_left_orgs,
    update_org_create,
)
from mobe.core.domain.cells.kinds.org.network.status.view import network_view
from mobe.kernel import canonical_user_uri, ipc_errors, parse_user_uri
from mobe.identity import (
    BootstrapStep,
    DeviceRecord,
    id_form_minting,
    mark_first_published,
    read_device_record,
    JoinTokenLedger,
)
from mobe.identity import (
    ACTION_INVITE,
    ACTION_REMOVE,
    ACTION_WRITE,
    DirectoryDevice,
    InviteLink,
    OrgPolicy,
    RESOURCE_DIRECTORY_ALL,
    RESOURCE_ORG_MEMBERS,
    bootstrap_yaml,
    decode_invite,
    default_bootstrap,
    encode_invite,
    invite_deep_link,
    parse_bootstrap_yaml,
)

from mobe.core.runtime.ports import (
    InviteGrant, MembershipSnapshot, Op, RemovalJournalPort, Scope, TailnetError, TailnetPort,
)
from .tailnet import TailnetLifecycle
from .tailnet.budget import JoinBudget
from .lifecycle import (
    annotate_deleted_orgs,
    annotate_unbound_org_cells,
    delete_org,
    refuse_deleted_or_unbound,
    require_roster_write_authority,
    skip_unbound_leave_processing,
)
from .lifecycle.leave import (
    complete_leave, leave_org, prepare_leave, require_settled_departure, settle_leave,
)

JOIN_RETRY_SECONDS = 0.5
DEFAULT_JOIN_TIMEOUT_SECONDS = 30.0
DEFAULT_INVITE_TTL_SECONDS = 3600.0

_Logger = Callable[..., None]


class OrgNetworkError(RuntimeError):
    """A typed org-network failure; ``code`` is the IPC-facing code."""

    def __init__(self, code: str, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


def _canonical_member_uri(user: str) -> str:
    """Validate IPC member input and return its canonical OrgFS key."""

    if user.startswith("user:"):
        if parse_user_uri(user) is None:
            raise ValueError("user must be a canonical user:<owner> URI")
        return user
    return canonical_user_uri(user)


class OrgNetworkService(TailnetLifecycle):
    """Organization lifecycle on top of the OrgFS directory (§4.3)."""

    def __init__(
        self,
        *,
        fs: OrgFs,
        home: Path,
        node_id: str,
        owner: str,
        attach: Callable[..., Any],
        removals: RemovalJournalPort | None,
        store: OrgFsDirectoryStore | None = None,
        invalid_devices: InvalidDeviceQuarantine | None = None,
        policy: OrgPolicy | None = None,
        map_peer: Callable[[str, str], int | None] | None = None,
        unmap_peer: Callable[[str], None] | None = None,
        derive_client_key: Callable[[str], str] | None = None,
        local_server_public: Callable[[], str | None] | None = None,
        request_redial: Callable[[], None] | None = None,
        read_own_address: Callable[[], str | None] | None = None,
        forwarding_status: Callable[[], Mapping[str, Any] | None] | None = None,
        tailnet: TailnetPort | None = None,
        start_tailnet: Callable[[], None] | None = None,
        membership_timeout: float | None = None,
        network_probe: Callable[[], MembershipSnapshot | dict] | None = None,
        network_isolated: bool = False,
        logger: _Logger | None = None,
        invite_ttl_seconds: float = DEFAULT_INVITE_TTL_SECONDS,
        join_timeout_seconds: float = DEFAULT_JOIN_TIMEOUT_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        ensure_owner_cell: Callable[[str, str], Mapping[str, Any] | None] | None = None,
        owner_cell_roster: Callable[[str], Mapping[str, Any] | None] | None = None,
        org_cell_bound: Callable[[str, str], bool | None] | None = None,
        owner_cell_binding: Callable[[str], Mapping[str, Any] | None] | None = None,
        encryption_key: Callable[[], Mapping[str, str] | None] | None = None,
        discard_member_replicas: Callable[..., None] | None = None,
        agent_cell_departure: Callable[..., None] | None = None,
        detach_zenoh: Callable[[str], None] | None = None,
        run_detach: Callable[..., Any] | None = None,
        request_mailbox_ports: Any | None = None,
        deployed_issuer: Callable[[], str | None] | None = None,
        on_request_policy_changed: Callable[[str, str, bool], None] | None = None,
        org_registry_claim: Any | None = None,
        uuid_factory: Callable[[], str] | None = None,
    ) -> None:
        self._fs = fs
        self._home = Path(home)
        self._node_id = node_id
        self._owner = owner.removeprefix("user:")
        self._log = logger or (lambda *_args, **_fields: None)
        if store is None:
            if invalid_devices is None:
                raise TypeError("invalid_devices is required when store is not supplied")
            store = OrgFsDirectoryStore(
                fs,
                logger=self._log,
                invalid_devices=invalid_devices,
            )
        self._store = store
        self._policy: OrgPolicy = (
            policy
            if policy is not None
            else OrgFsDerivedPolicy(
                fs,
                logger=lambda level, event, **fields: self._log(
                    level, "org", event, **fields
                ),
            )
        )
        self._attach = attach
        self._removals = removals
        self._map_peer = map_peer
        self._unmap_peer = unmap_peer
        self._derive_client_key = derive_client_key
        self._local_server_public = local_server_public
        self._request_redial = request_redial
        self._read_own_address = read_own_address
        self._forwarding_status = forwarding_status
        self._tailnet = tailnet
        self._start_tailnet = start_tailnet
        self._membership_timeout = membership_timeout
        self._network_probe = network_probe
        self._network_isolated = network_isolated
        self._invite_ttl_seconds = invite_ttl_seconds
        self._join_timeout_seconds = join_timeout_seconds
        self._join_budget: JoinBudget | None = None
        self._sleep = sleep
        self._now = now
        self._ensure_owner_cell, self._read_owner_cell_roster = ensure_owner_cell, owner_cell_roster
        self._org_cell_bound = org_cell_bound
        self._owner_cell_binding = owner_cell_binding
        self._encryption_key = encryption_key
        self._discard_member_replicas = discard_member_replicas
        self._agent_cell_departure = agent_cell_departure
        self._detach_zenoh = detach_zenoh
        self._run_detach = run_detach
        self._request_mailbox_ports = request_mailbox_ports
        self._deployed_issuer = deployed_issuer
        self._on_request_policy_changed = on_request_policy_changed
        self._org_registry_claim = org_registry_claim
        self._uuid_factory = uuid_factory
        self._join_tokens = JoinTokenLedger(self._home / "org" / "join-consumed.json")

    @serialized_create
    def prepare_create_claim(
        self,
        org: str,
        *,
        parent: str | None = None,
        reserve_uuid: bool = True,
        claim_op: Any = "ordinary",
        verified_default_org_id: str | None = None,
        initial_name: str | None = None,
        requested_space_id: str | None = None,
    ) -> CreateClaimPlan:
        """Local pre-check and intent UUID4 reservation for off-turn registry claim."""

        return prepare_create_claim(
            self,
            org,
            parent=parent,
            reserve_uuid=reserve_uuid,
            claim_op=claim_op,
            verified_default_org_id=verified_default_org_id,
            initial_name=initial_name,
            requested_space_id=requested_space_id,
        )

    @serialized_create
    def abort_unallocated_create_intent(
        self, org: str, expected_space_id: str | None = None
    ) -> bool:
        """Clear an unallocated local create intent after a terminal claim refusal."""

        return abort_unallocated_create_intent(self, org, expected_space_id)

    @serialized_create
    def create(
        self,
        org: str,
        *,
        parent: str | None = None,
        claimed_space_id: str | None = None,
        initial_name: str | None = None,
    ) -> dict[str, Any]:
        """Create or resume the creator's org directory and ACL spaces."""

        return run_org_create(
            self,
            org,
            parent=parent,
            claimed_space_id=claimed_space_id,
            initial_name=initial_name,
            update_create=update_org_create,
        )

    def repair_candidates(self, org: str | None = None) -> list[dict[str, Any]]:
        """Return creator-owned org repair candidates without applying them."""

        return repair_candidates(
            self._fs,
            home=self._home,
            node_id=self._node_id,
            owner=self._owner,
            org=org,
            service=self,
        )

    def repair(self, org: str | None = None, *, apply: bool = False) -> dict[str, Any]:
        """Preview or resume incomplete creator-owned org creations."""

        candidates = self.repair_candidates(org)
        repaired: list[dict[str, Any]] = []
        if apply:
            for candidate in candidates:
                if candidate["repairable"]:
                    repaired.append(self.create(str(candidate["org"])))
        return {"apply": apply, "candidates": candidates, "repaired": repaired}

    def invite(self, org: str) -> dict[str, Any]:
        """Issue a one-time organization link valid for at most one hour."""
        if self._network_isolated:
            raise OrgNetworkError(
                "MEMBERSHIP_NOT_INITIALIZED", "Tailnet sidecar unavailable."
            )
        self._require_allows(
            org=org, action=ACTION_INVITE, resource=RESOURCE_ORG_MEMBERS
        )
        space = self._require_space(org)
        record = self._require_device_record()
        address = self._own_address()
        if address is None:
            raise OrgNetworkError(
                "DEVICE_ADDRESS_UNAVAILABLE",
                "the forwarding sidecar has not written this device's "
                "Tailcat address yet; retry once the daemon is connected",
            )
        acl_space = self._require_acl_space(org)
        refuse_deleted_or_unbound(self, org, space.space_id)
        sub_parent, _ = sub_org_binding(self._fs, self._home, org, space_id=space.space_id)
        if sub_parent is not None:
            sub_ctx = walk_parent_chain(self, child_org=org, parent_org=sub_parent)
            scope = Scope(space.space_id, sub_ctx.tailnet_id, False, sub_ctx.parent_space_id)
        else:
            scope = Scope(local_scope_id=space.space_id)
        issued_at = self._now()
        expiry = issued_at + timedelta(seconds=min(3600, self._invite_ttl_seconds))
        op = Op(operation_id=uuid.uuid4().hex, deadline=self._membership_timeout)
        grant = InviteGrant(space_id=space.space_id, expires_at_ms=int(expiry.timestamp() * 1000))
        try:
            target = self._bind_scope(scope)
            self._prepare_tailnet()
            receipt = self._tailnet_port().invite(target, grant, op)
        except TailnetError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error
        tailnet_invite = receipt.to_dict()["invite"]
        steps = default_bootstrap()
        workflow_yaml = bootstrap_yaml(steps)
        token = self._new_token()
        expires_at = expiry.isoformat().replace("+00:00", "Z")
        link = InviteLink(
            org=org,
            space_id=space.space_id,
            acl_space_id=acl_space.space_id,
            inviter=record.owner,
            inviter_device=record.device_id,
            inviter_address=address,
            token=token,
            workflow_yaml=workflow_yaml,
            workflow_sha256=hashlib.sha256(workflow_yaml.encode("utf-8")).hexdigest(),
            expires_at=expires_at,
            tailnet=tailnet_invite,
            parent_org=sub_parent,
        )
        deep_link = invite_deep_link(link)
        encoded = encode_invite(link)
        token_id = hashlib.sha256(token.encode("utf-8")).hexdigest()
        store_org_invite(
            self,
            org,
            token_id,
            {
                "org": org,
                "inviteId": tailnet_invite["inviteId"],
                "operationId": op.operation_id,
                "inviter": record.owner,
                "inviterDevice": record.device_id,
                "tokenDigest": token_id,
                "workflowSha256": link.workflow_sha256,
                "createdAt": issued_at.isoformat(),
                "expiresAt": expires_at,
            },
        )
        from .preview import publish_link
        from .request.store import MailboxStoreError, mailbox_space_lock

        if hasattr(self._tailnet, "project_invitation"):
            try:
                with mailbox_space_lock(self._home, space.space_id):
                    publish_link(self, link, op.operation_id, encoded)
            except MailboxStoreError:
                self._log("warn", "org", "org.invite_preview_unavailable")
        self._log(
            "info", "org", "org.invite", org=org, spaceId=space.space_id
        )
        return {
            "org": org,
            "spaceId": space.space_id,
            "aclSpaceId": acl_space.space_id,
            "link": deep_link,
            "deepLink": deep_link,
            "command": f"mobe org join '{deep_link}'",
            "invite": encoded,
            "expiresAt": expires_at,
        }

    def execute(self, link: str) -> dict[str, Any]:
        """Decode a link and run its declarative join workflow (§2.5)."""
        return execute_join(self, decode_invite(link))

    def join(self, link: str) -> dict[str, Any]:
        """Join via a bare token, HTTPS URL, or deep link (§5.1)."""
        return self.execute(link)

    def address(self, org: str) -> dict[str, Any]:
        """Return the shareable public BetterAuth mailbox address of ``org``."""
        from .request import org_address

        return org_address(self, org)

    def prepare_request_policy_set(self, org: str, accept: bool | None) -> Any:
        """Local pre-check for ``org.request_policy.set`` (safe inside an actor turn)."""
        from .request import prepare_request_policy_set

        return prepare_request_policy_set(self, org, accept)

    def commit_request_policy_set(
        self, org: str, accept: bool | None, *, issuer: str | None = None, mailbox_id: str | None = None,
        plan: Any = None,
    ) -> dict[str, Any] | None:
        """Local OrgFS commit for ``org.request_policy.set`` (safe inside an actor turn)."""
        from .request import commit_request_policy_set

        return commit_request_policy_set(self, org, accept, issuer=issuer, mailbox_id=mailbox_id, plan=plan)

    def set_request_policy(self, org: str, accept: bool) -> dict[str, Any]:
        """Enable or disable BetterAuth mailbox join requests for ``org``."""
        from .request import set_request_policy

        return set_request_policy(self, org, accept)

    def issue_bound_invite(self, *, sidecar_mailbox: Any, **kwargs: Any) -> Any:
        """Issue and seal one P1 bound invite for a BetterAuth mailbox request."""
        from .request import issue_bound_credential

        return issue_bound_credential(self, sidecar_mailbox=sidecar_mailbox, **kwargs)

    def _validate_join(self, parsed: InviteLink) -> tuple[tuple[BootstrapStep, ...], DeviceRecord]:
        require_settled_departure(self, parsed.org)
        try:
            record = self._require_device_record()
        except (OSError, ValueError) as error:
            raise OrgNetworkError(
                ipc_errors.IDENTITY_CONFLICT, "local device identity is unreadable"
            ) from error
        if record.owner.removeprefix("user:") != self._owner or record.device_id != self._node_id:
            raise OrgNetworkError(
                ipc_errors.IDENTITY_CONFLICT, "local device does not match the signed-in identity"
            )
        verify_sub_org_join_link(self, parsed)
        try:
            steps = parse_bootstrap_yaml(parsed.workflow_yaml)
        except ValueError as error:
            raise OrgNetworkError(ipc_errors.INVALID_ARGUMENT, "invitation workflow is invalid") from error
        return steps, record

    def leave(self, org: str, *, confirmed: bool = False,
              operation_id: str | None = None, device_ids: list[str] | None = None) -> dict[str, Any]:
        """Preview or confirm the member's local departure from ``org``."""
        return leave_org(self, org, confirmed=confirmed, operation_id=operation_id, device_ids=device_ids)

    def leave_prepare(self, org: str, *, confirmed: bool = False, operation_id: str | None = None,
                      device_ids: list[str] | None = None) -> dict[str, Any]:
        """Preview, or persist a confirmed departure as pending."""
        return prepare_leave(self, org, confirmed=confirmed, operation_id=operation_id, device_ids=device_ids)

    def leave_settle(self, org: str, operation_id: str) -> None:
        """Write/publish leave, discard local replicas, then detach Zenoh and Tailcat."""
        settle_leave(self, org, operation_id)

    def leave_complete(self, org: str, operation_id: str) -> dict[str, Any]:
        """Record a settled departure as complete."""
        return complete_leave(self, org, operation_id)

    def remove(self, org: str, user: str, *, confirmed: bool = False,
               operation_id: str | None = None, device_ids: list[str] | None = None,
               project_devices: Callable[[str, dict], None] | None = None) -> dict[str, Any]:
        """Remove ``user``; their protected rows remain as inert history."""
        _canonical_member_uri(user)
        self._require_allows(
            org=org, action=ACTION_REMOVE, resource=RESOURCE_ORG_MEMBERS
        )
        space = self._require_space(org)
        refuse_deleted_or_unbound(self, org, space.space_id)
        operation = self._removal(org, user, confirmed=confirmed, operation_id=operation_id,
                                  device_ids=device_ids, project_devices=project_devices)
        return {'org': org, 'spaceId': space.space_id, 'user': user, **operation}

    def _remove_orgfs_member(self, org: str, space_id: str, user: str) -> None:
        """Drop ``user`` from both OrgFS spaces; an absent membership is success.

        Membership rows key users verbatim (usually ``user:<name>``) while
        protected rows carry the bare owner name, so both forms are tried.
        """

        candidates = [user] if user.startswith("user:") else [user, canonical_user_uri(user)]
        for candidate in candidates:
            try:
                self._fs.remove_member(space_id, candidate)
            except OrgFsError as error:
                if error.code != "invalid-argument":
                    raise
            self._remove_acl_member(org, candidate)

    def _remove_acl_member(self, org: str, user: str) -> None:
        acl_space = self._require_acl_space(org)
        try:
            self._fs.remove_member(acl_space.space_id, user)
        except OrgFsError as error:
            if error.code != "invalid-argument":
                raise

    @serialized_create
    def delete(self, org: str, *, confirmed: bool = False,
               operation_id: str | None = None) -> dict[str, Any]:
        """Preview or confirmed-execute the org deletion (owner only, W9/D1)."""

        self._require_allows(org=org, action="delete", resource="org")
        return delete_org(self, org, confirmed=confirmed, operation_id=operation_id)

    def list(self) -> dict[str, Any]:
        """List this node's orgs and its intentionally left organizations."""

        return list_orgs_payload(self)

    def leave_request_orgs(self) -> tuple[str, ...]:
        """Return owner/admin orgs eligible for maintenance leave processing."""

        return tuple(
            org
            for org in self._orgs()
            if self._policy.allows(
                org=org,
                subject=self._owner,
                action=ACTION_REMOVE,
                resource=RESOURCE_ORG_MEMBERS,
            )
        )

    def process_leave_requests(self, org: str | None = None) -> dict[str, Any]:
        """Owner/admin reconcile: fulfill every pending leave request."""

        processed: list[dict[str, Any]] = []
        skipped: list[str] = []
        unbound: list[str] = []
        orgs = (org,) if org is not None else self._orgs()
        for org in orgs:
            if not self._policy.allows(
                org=org,
                subject=self._owner,
                action=ACTION_REMOVE,
                resource=RESOURCE_ORG_MEMBERS,
            ):
                continue  # not this node's job: only owner/admin process leaves
            space = self._require_space(org)
            if skip_unbound_leave_processing(self, org, space.space_id):
                unbound.append(org)
                continue
            try:
                requests = self._store.list_leave_requests(org)
            except (OrgFsError, ValueError) as error:
                self._log(
                    "warn",
                    "org",
                    "org.leaves.list-failed",
                    org=org,
                    detail=str(error),
                )
                skipped.append(org)
                continue
            is_sub = sub_org_binding(self._fs, self._home, org)[0] is not None
            handled_users: set[str] = set()
            candidates = [
                (user, record.get("requestedAt"))
                for user, record in sorted(requests.items())
                if leave_request_admitted(self._store, self._log, org, user)
            ]
            if not is_sub:
                handled_users = {user.removeprefix("user:") for user, _ in candidates}
                for owner in self._pending_self_leave_owners(space.space_id):
                    if owner not in handled_users:
                        candidates.append((owner, None))
            for user, requested_at in candidates:
                leave_id = None
                if is_sub:
                    seat = requests[user].get("memberAddedAt")
                    if not isinstance(seat, str) or not seat:
                        continue
                    leave_id = uuid.uuid5(uuid.NAMESPACE_OID, f"{space.space_id}/{user}/{seat}").hex
                try:
                    operation = self._removal(org, user, confirmed=not is_sub, process_leave=True, operation_id=leave_id)
                    if operation['phase'] != 'complete':
                        skipped.append(org)
                        continue
                    removed_devices = operation['deviceIds']
                except OrgNetworkError as error:
                    self._log("warn", "org", "org.leaves.removal-failed", org=org, user=user, code=error.code)
                    continue
                processed.append(
                    {
                        "org": org,
                        "user": user,
                        "removedDevices": removed_devices,
                        "requestedAt": requested_at,
                    }
                )
        if processed:
            self._log("info", "org", "org.leaves.processed", count=len(processed))
        return {"processed": processed, "skipped": skipped, "unbound": unbound}

    def network(self, org: str | None = None) -> dict[str, Any]:
        """The three-pane network view (§2.6), each pane with its source."""

        orgs = [org] if org is not None else self._orgs()
        record = self._require_device_record()
        view = network_view(
            fs=self._fs,
            store=self._store,
            node_id=self._node_id,
            owner=self._owner,
            orgs=orgs,
            org=org,
            require_allows=self._require_allows,
            authorization_error=OrgNetworkError,
            forwarding_status=self._forwarding_status,
            own_address=self._own_address,
            server_public=record.server_public,
            logger=self._log,
            device_uid=record.device_uid,
        )
        annotate_unbound_org_cells(self, view, orgs)
        annotate_deleted_orgs(self, view, org)
        return view

    def configure_authorities(
        self, org: str, *, policy: str | None = None, add: str | None = None, remove: str | None = None,
    ) -> dict[str, Any]:
        from .authorities import configure

        result = configure(self, org, policy=policy, add=add, remove=remove)
        self.reconcile_authorities(org)
        return result

    def reconcile_authorities(self, org: str | None = None) -> None:
        from .authorities import project

        if self._network_isolated:
            return
        for name in [org] if org else self._orgs():
            try:
                project(self, name)
            except (OrgNetworkError, OrgFsError) as error:
                if org is not None:
                    raise
                self._log("warn", "org", "org.authorities.pending", org=name, code=error.code)

    def require_roster_write_authority(self, org: str, space_id: str) -> None:
        """M2: refuse org-cell roster writes off the tailnet authority device."""

        from .create.sub_org import effective_tailnet_id

        tailnet_id = effective_tailnet_id(self._fs, self._home, org, space_id=space_id)
        if self._network_isolated and tailnet_id != space_id:
            return
        require_roster_write_authority(
            self._tailnet_status,
            self._bind_scope,
            org,
            tailnet_id,
            inherited=tailnet_id != space_id,
        )

    def publish_self(self) -> dict[str, Any]:
        """Write this device into every org it belongs to (§4.3)."""
        published: list[str] = []
        skipped: list[dict[str, str]] = []
        errors: list[dict[str, str]] = []
        for org in self._orgs():
            try:
                if self._publish_into(org):
                    published.append(org)
            except OrgNetworkError as error:
                skipped.append({"org": org, "reason": error.code})
            except Exception as error:
                errors.append({'org': org, 'code': getattr(error, 'code', 'PUBLISH_FAILED'),
                               'errorType': type(error).__name__})
        if published or skipped or errors:
            self._log(
                "info", "org", "org.publish_self", published=published, skipped=skipped
            )
        return {"published": published, "skipped": skipped, "errors": errors}

    def directory_peers(self) -> dict[str, str]:
        """Compatibility name: sidecar roster candidates only."""
        return self._tailnet_candidates()

    def _execute_step(self, link: InviteLink, kind: str, *, attempt: JoinAttempt) -> str:
        if kind == "connect-inviter":
            self._connect_join_peers(link)
            return "tailnet redeemed; selected roster candidates mapped"
        if kind == "join-org":
            attempt.join_spaces()
            await_org_join_bodies(self, link.space_id, link.acl_space_id, org=link.org)
            return "joined the org directory and ACL spaces"
        if kind == "register-device":
            try:
                self._publish_into(link.org)
            except OrgNetworkError as error:
                return f"skipped ({error.code}); publish_self will register it"
            return "registered this device in the org directory"
        if kind == "connect-members":
            receipt = self._connect_org_peers(link.org)
            return f"mapped {len(receipt.mapped_peers)} member device(s)"
        raise OrgNetworkError(
            ipc_errors.INVALID_ARGUMENT, f"unknown bootstrap step {kind!r}"
        )

    def _join_with_retry(self, space_id: str, *, await_reconciliation: bool = False) -> None:
        deadline = time.monotonic() + self._join_timeout_seconds
        leg = "join-orgfs"
        budget = self._join_budget
        unready_error: OrgFsError | None = None
        seat_error: OrgFsError | None = None

        def remaining(maximum: float | None = None) -> float:
            assert budget is not None
            try:
                return budget.remaining(leg, maximum)
            except OrgNetworkError:
                if kept := budget.kept_refusal(unready_error, seat_error):
                    raise kept from None
                raise

        while True:
            timeout = remaining() if budget is not None else None
            kept_error = unready_error or seat_error
            if self._join_timeout_seconds > 0 and (timeout is not None or kept_error is not None):
                space_remaining = max(0.0, deadline - time.monotonic())
                space_remaining = budget.seat_wait(seat_error, space_remaining) if budget else space_remaining
                if space_remaining == 0 and (kept_error is not None or budget is not None and budget.seat_spent()):
                    raise kept_error or OrgFsError("unavailable", budget.seat_timeout(leg))
                timeout = space_remaining if timeout is None else min(timeout, space_remaining)
            try:
                self._fs.join(space_id) if timeout is None else self._fs.join(space_id, timeout=timeout)
                if budget is not None:
                    budget.remaining(leg)
                return
            except OrgFsError as error:
                if (
                    kept_error is not None and timeout is not None and error.code == "unavailable"
                    and error.details.get("leg") == leg and error.details.get("budgetSeconds") == timeout
                ):
                    raise kept_error from error
                error = JoinBudget.refusal_to_report(seat_error or unready_error, error)
                reason = error.details.get("reason")
                unready_error = error if reason == "holder-not-ready" or (error.code == "not-a-member" and reason == "roster-unavailable") else None
                awaiting_seat = (
                    await_reconciliation and budget is not None
                    and error.code == "not-a-member" and reason in (None, "not-a-member", "not-invited")
                )
                seat_error = error if awaiting_seat else None
                retryable = unready_error is not None or awaiting_seat or error.code == "no-holder-online" or (
                    (error.code, reason) in (("not-a-member", "supplier-not-online"), ("unavailable", "sync-interrupted"))
                )
                if budget is not None:
                    remaining()
                if not retryable:
                    raise
                wait = min(JOIN_RETRY_SECONDS, deadline - time.monotonic())
                wait = budget.seat_wait(seat_error, wait) if budget is not None else wait
                if wait <= 0:
                    raise error
                if budget is not None:
                    wait = remaining(wait)
                self._sleep(wait)
                if budget is not None and budget.seat_spent():
                    raise error
                if awaiting_seat and time.monotonic() >= deadline:
                    remaining()
                    raise error

    def _publish_into(self, org: str) -> bool:
        """Write this device's row into one org's directory.

        A missing address (sidecar not up yet) or a missing device record
        is a not-ready state, not a failure of the org operation itself:
        it raises :class:`OrgNetworkError` so each caller can decide —
        create swallows it, publish_self reports it, execute names it in
        the step detail — and the refresh path republishes once the
        address appears.
        """

        record = read_device_record(self._home)
        if record is None:
            raise OrgNetworkError(
                "DEVICE_RECORD_MISSING",
                "no device record under the mobe home; run login to "
                "provision the device key first",
            )
        address = self._own_address()
        if address is None:
            raise OrgNetworkError(
                "DEVICE_ADDRESS_UNAVAILABLE",
                "the forwarding sidecar has not written this device's "
                "Tailcat address yet",
            )
        published_at = self._now().isoformat()
        binding = mark_first_published(self._home, published_at)
        directory_devices = self._store.list_devices(org)
        own_identity = (self._owner, self._node_id)
        current = next(
            (
                candidate
                for candidate in directory_devices
                if (
                    candidate.owner.removeprefix("user:"),
                    candidate.device_id,
                )
                == own_identity
            ),
            None,
        )
        if record.owner != self._owner and not self._policy.allows(
            org=org,
            subject=self._owner,
            action=ACTION_WRITE,
            resource=RESOURCE_DIRECTORY_ALL,
        ):
            raise OrgNetworkError(
                "ORG_ACTION_NOT_AUTHORIZED",
                f"writing device {record.device_id!r} in org {org!r} is not allowed",
            )
        # Directory publication is business metadata, never transport admission.
        client_public_by_server: dict[str, str] = {}
        device = DirectoryDevice(
            device_id=record.device_id,
            owner=record.owner,
            server_public=record.server_public,
            client_public=record.client_public,
            address=address,
            key_generation=record.key_generation,
            updated_at=published_at,
            client_public_by_server=client_public_by_server,
            machine_fingerprint=(binding.machine_fingerprint if binding is not None else None),
            first_published_at=(binding.first_published_at if binding is not None else None),
            device_uid=record.device_uid if id_form_minting() else None,
            **published_pair(self._encryption_key, current=current),
        )
        if current is not None and (
            current.server_public == device.server_public
            and current.client_public == device.client_public
            and current.client_public_by_server == device.client_public_by_server
            and current.address == device.address
            and current.key_generation == device.key_generation
            and current.machine_fingerprint == device.machine_fingerprint
            and current.first_published_at == device.first_published_at
            and current.device_uid == device.device_uid
            and (current.encryption_key_id, current.encryption_public_key) == (device.encryption_key_id, device.encryption_public_key)
        ):
            return False
        self._store.put_device(org, device)
        return True

    def _add_directory_peer(
        self,
        rows: dict[tuple[str, str], str],
        device: DirectoryDevice,
    ) -> None:
        identity = (device.owner.removeprefix("user:"), device.device_id)
        if identity == (self._owner, self._node_id) or not device.address:
            return
        rows.setdefault(identity, device.address)

    @staticmethod
    def _render_directory_peers(
        rows: Mapping[tuple[str, str], str],
    ) -> dict[str, str]:
        return {
            OrgNetworkService._peer_label(owner, device_id): address
            for (owner, device_id), address in sorted(rows.items())
        }

    @staticmethod
    def _peer_label(owner: str, device_id: str) -> str:
        return f"{owner.removeprefix('user:')}/{device_id}"

    def _require_allows(self, *, org: str, action: str, resource: str) -> None:
        if not self._policy.allows(
            org=org, subject=self._owner, action=action, resource=resource
        ):
            raise OrgNetworkError(
                "ORG_ACTION_NOT_AUTHORIZED",
                f"{action!r} on {resource!r} in org {org!r} is not allowed",
            )

    def _orgs(self) -> list[str]:
        """This node's live orgs: store orgs minus left and deleted ones."""

        left = set(read_left_orgs(self._home))
        return [
            org
            for org in self._store.orgs()
            if org not in left and self._org_state(org) != "deleted"
        ]

    def _org_state(self, org: str) -> str:
        return self._org_state_details(org)[0]

    def _org_state_details(
        self, org: str
    ) -> tuple[str, dict[str, object] | None]:
        details = getattr(self._store, "org_state_details", None)
        state_reader = details or getattr(self._store, "org_state", None)
        if state_reader is None:
            acl_space, _reason = resolve_org_acl_space(self._fs, org)
            return ("legacy-active" if acl_space is not None else "partial"), None
        try:
            result = state_reader(org)
            return result if details is not None else (result, None)
        except (OrgFsError, ValueError) as error:
            self._log("warn", "org", "org.state.unreadable", org=org, detail=str(error))
            return "partial", None

    def _role_of(self, org: str) -> str | None:
        role_of = getattr(self._policy, "role_of", None)
        if role_of is None:
            return None
        return role_of(org, self._owner)

    def _remove_member_and_devices(
        self, org: str, space_id: str, user: str
    ) -> list[str]:
        """Drop ``user``'s membership row without owner-writing their rows.

        Membership rows key users verbatim (usually ``user:<name>``) while
        protected rows carry the bare owner name.  Both membership forms are
        tried; an already-gone membership is idempotent success.  Meta-driven
        readers make the retained protected rows inert.
        """

        operation = self._removal(org, user, confirmed=False)
        return operation['deviceIds'] if operation['phase'] == 'complete' else []

    def _require_map_peer(self) -> Callable[[str, str], int | None]:
        if self._map_peer is None:
            raise OrgNetworkError(
                "FORWARDING_UNAVAILABLE",
                "forwarding is not configured on this daemon",
            )
        return self._map_peer

    def _require_device_record(self) -> DeviceRecord:
        record = read_device_record(self._home)
        if record is None:
            raise OrgNetworkError(
                "DEVICE_RECORD_MISSING",
                "no device record under the mobe home; run login to "
                "provision the device key first",
            )
        return record

    def _own_address(self) -> str | None:
        if self._read_own_address is None:
            return None
        return self._read_own_address()

    def _new_token(self) -> str:
        return secrets.token_urlsafe(24)

    def _find_space(self, name: str) -> Any | None:
        return find_org_space(self._fs, name)

    def _require_space(self, org: str) -> Any:
        return require_org_space(self, org)

    def _require_acl_space(self, org: str) -> Any:
        return require_org_acl_space(self, org)

__all__ = ["OrgNetworkError", "OrgNetworkService", "OrgFsDirectoryStore"]
