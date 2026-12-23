# Decisions:
# - 2026-11-25, orgfs-minimal design section 5 (C5): a self-leave request
#   records memberAddedAt from the requester's current member row.  When the
#   member table cannot be read the field is omitted rather than failing the
#   leave; the owner's sweep then treats the request as stale.
# - 2026-12-11, org-network-membership slice 4 (section 3.2): when the
#   authority sweep invokes ``_removal(..., process_leave=True)`` for a root
#   org, the admitted OrgFS leave record confirms the removal directly with
#   ``reason='self-leave'`` and ``document_confirmed=True``.  Unfinished
#   ``self-leave`` journals are discovered via ``_pending_self_leave_owners``
#   so the next sweep finishes any interrupted revoke without new queues.
# - 2026-12-12, tailnet-module-unification slice 1: bind, status/candidates,
#   and tailnet creation route through the injected per-home TailnetPort
#   (mobe.core.runtime.ports).  Old resolve and inline initialization/seed
#   branches are removed; attach/detach/revoke remain until slices 2-3.
# - 2026-12-12, tailnet-module-unification slice 2: org join redemption and
#   ACL-resume paths route through TailnetPort.join with root or inherited
#   sub-space bindings while preserving join budgets, durable token consume
#   ordering, and attach-backed peer mapping + redial.
# - 2026-12-13, tailnet-module-unification slice 3: retired _detach_tailnet,
#   RemovalJournal, and forwarding.membership.revoke; local org leave uses
#   TailnetLeavePort and member/device removal uses explicit callback-free
#   TailnetRevokePort stages (prepare_revoke -> OrgFS -> commit_revoke ->
#   owner cell projection -> mark_revoke_projected).
# - 2026-12-13, tailnet-module-unification slice 4: retired _tailnet_raw_call
#   and _tailnet_call; deletion, authority, binding, and policy route through
#   TailnetStatusPort, TailnetLeavePort, and TailnetDestroyPort.
"""Org lifecycle operations over the injected tailnet port and transitional hooks."""
from __future__ import annotations

from dataclasses import replace

from mobe.core.runtime.ports import (
    AllLocal,
    AuthoritySeed,
    Binding,
    ConfirmedDevices,
    Op,
    RedeemInvite,
    ResumeReceipt,
    RevokeRequest,
    Scope,
    TailnetError,
)
from mobe.identity import directory_owner_principal
from mobe.kernel import ipc_errors


class TailnetLifecycle:
    def _tailnet_port(self):
        from ..service import OrgNetworkError

        port = getattr(self, "_tailnet", None)
        if port is None:
            raise OrgNetworkError(
                "MEMBERSHIP_NOT_INITIALIZED",
                "Tailnet sidecar unavailable.",
            )
        return port

    def _bind_scope(self, scope):
        return self._tailnet_port().bind(scope)

    def _prepare_tailnet(self):
        if self._start_tailnet is not None:
            self._start_tailnet()

    def _membership_deadline(self, leg: str, deadline=None) -> float | None:
        bound = self._membership_timeout if deadline is None else deadline
        if self._join_budget is not None:
            return self._join_budget.remaining(leg, bound)
        return bound

    def _tailnet_status(
        self,
        selection=None,
        *,
        deadline=None,
    ):
        from ..service import OrgNetworkError

        target = AllLocal() if selection is None else selection
        try:
            self._prepare_tailnet()
            bound = self._membership_deadline("membership-status", deadline)
            return self._tailnet_port().status(
                target,
                deadline=bound,
            )
        except TailnetError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error

    def _ensure_new_tailnet(self, space, *, sub_context=None):
        from ..service import OrgNetworkError

        port = self._tailnet_port()
        if sub_context is not None:
            binding = port.bind(
                Scope(
                    local_scope_id=space.space_id,
                    tailnet_id=sub_context.tailnet_id,
                    owns_network=False,
                    parent_scope_id=sub_context.parent_space_id,
                )
            )
            seed = AuthoritySeed()
        else:
            binding = port.bind(Scope(local_scope_id=space.space_id))
            roster = self._owner_cell_roster(f"group-{space.space_id}")
            seed = AuthoritySeed(roster=roster)
        op = Op(
            operation_id="create-" + space.space_id,
            deadline=getattr(self, "_membership_timeout", None),
        )
        try:
            if binding.owns_network:
                self._prepare_tailnet()
            return port.create(binding, seed, op)
        except TailnetError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error

    def _owner_cell_roster(self, org):
        callback = getattr(self, "_read_owner_cell_roster", None)
        return callback(org) if callback is not None else None

    def _resolve_membership_target(self, org, *, space_id=None) -> Binding:
        from ..create.sub_org import effective_tailnet_id, sub_org_binding

        resolved_space_id = (
            space_id if space_id is not None else self._require_space(org).space_id
        )
        parent_org, _ = sub_org_binding(
            self._fs, self._home, org, space_id=resolved_space_id
        )
        tailnet_id = effective_tailnet_id(
            self._fs, self._home, org, space_id=resolved_space_id
        )
        if parent_org is not None or tailnet_id != resolved_space_id:
            return self._bind_scope(
                Scope(
                    local_scope_id=resolved_space_id,
                    tailnet_id=tailnet_id,
                    owns_network=False,
                )
            )
        return self._bind_scope(Scope(local_scope_id=resolved_space_id))

    def _resolve_leave_target(
        self,
        org,
        *,
        space_id=None,
        parent_org=None,
        tailnet_id=None,
        owns_network=None,
    ) -> Binding:
        if (
            owns_network is None
            and parent_org is None
            and tailnet_id is None
            and space_id is not None
        ):
            from ..create.sub_org import effective_tailnet_id, sub_org_binding

            parent_org, _ = sub_org_binding(
                self._fs, self._home, org, space_id=space_id
            )
            tailnet_id = effective_tailnet_id(
                self._fs, self._home, org, space_id=space_id
            )
        inherited = (
            owns_network is False
            or parent_org is not None
            or (
                isinstance(tailnet_id, str)
                and isinstance(space_id, str)
                and tailnet_id != space_id
            )
        )
        if inherited:
            if (
                isinstance(space_id, str)
                and space_id
                and isinstance(tailnet_id, str)
                and tailnet_id
                and tailnet_id != space_id
            ):
                return self._bind_scope(
                    Scope(
                        local_scope_id=space_id,
                        tailnet_id=tailnet_id,
                        owns_network=False,
                    )
                )
            return Binding(
                local_scope_id=space_id if isinstance(space_id, str) else "",
                network_owner_id="",
                tailnet_id="",
                owns_network=False,
            )
        effective = (
            space_id
            if isinstance(space_id, str) and space_id
            else (tailnet_id if isinstance(tailnet_id, str) else "")
        )
        return self._bind_scope(Scope(local_scope_id=effective))

    def _resolve_join_target(self, parsed) -> Binding:
        from ..create.sub_org import link_tailnet_id

        tailnet_id = link_tailnet_id(parsed)
        if parsed.space_id != tailnet_id:
            return self._bind_scope(
                Scope(
                    local_scope_id=parsed.space_id,
                    tailnet_id=tailnet_id,
                    owns_network=False,
                )
            )
        return self._bind_scope(Scope(local_scope_id=tailnet_id))

    def _redeem_tailnet(self, parsed):
        from ..service import OrgNetworkError

        try:
            target = self._resolve_join_target(parsed)
            self._prepare_tailnet()
            return self._tailnet_port().join(
                target,
                RedeemInvite(invite=parsed.tailnet),
                Op(
                    operation_id="redeem-" + parsed.tailnet["inviteId"],
                    deadline=self._membership_deadline("invite-redeem"),
                ),
            )
        except TailnetError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error

    def _attach_tailnet(self, parsed, *, resuming=False, on_redeemed=None, checked=None):
        from ..service import OrgNetworkError

        port = self._tailnet_port()
        try:
            if resuming:
                target = self._resolve_join_target(parsed)
                self._prepare_tailnet()
                invite_id = parsed.tailnet["inviteId"]
                return port.join(
                    target,
                    ResumeReceipt(
                        invite_id=invite_id,
                        expected_stage="complete",
                        announce=True,
                        address=self._own_address(),
                    ),
                    Op(
                        operation_id="resume-" + invite_id,
                        deadline=self._membership_deadline("member-announce"),
                    ),
                )
            if checked is None:
                receipt = self._redeem_tailnet(parsed)
            else:
                from ..preview.session import _invalid
                import uuid

                app, binding = checked
                target = self._resolve_join_target(parsed)
                binding.verify(app, self, actor=True)
                try:
                    receipt = port.confirm_invitation(
                        target, parsed.tailnet, binding.digest, binding.proof,
                        Op(operation_id=uuid.uuid4().hex, deadline=self._membership_deadline("invite-confirm-v1")),
                    )
                except TailnetError as error:
                    if error.code in {"INVITE_INVALID", "INVITE_CONSUMED", "MEMBER_CONFLICT", "INVITE_EXPIRED"}:
                        raise _invalid() from None
                    raise
            if on_redeemed is not None:
                on_redeemed()
            return port.announce_join(
                receipt,
                address=self._own_address(),
                deadline=self._membership_deadline("member-announce"),
            )
        except TailnetError as error:
            if error.code == "INVITE_WITHDRAWN":
                raise OrgNetworkError(
                    error.code, "The invitation was withdrawn. Ask the organization owner for a new link.",
                ) from error
            raise OrgNetworkError(error.code, str(error), error.details) from error

    def _connect_tailnet_peers(self, target: Binding, *, peers_reader=None):
        from ..service import OrgNetworkError

        reader = peers_reader if peers_reader is not None else self._tailnet_candidates
        try:
            return self._attach(
                target,
                peers=reader,
                map_peer=lambda peer, address: self._require_map_peer()(peer, address),
                redial=self._request_redial,
            )
        except TailnetError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error

    def _connect_join_peers(self, link):
        return self._connect_tailnet_peers(self._resolve_join_target(link))

    def _connect_org_peers(self, org):
        return self._connect_tailnet_peers(self._resolve_membership_target(org))

    def _tailnet_candidates(self, tailnet_id=None):
        from ..service import OrgNetworkError

        try:
            self._prepare_tailnet()
            return self._tailnet_port().candidates(
                tailnet_id=tailnet_id,
                deadline=self._membership_deadline("membership-status"),
            )
        except TailnetError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error

    def _own_member_added_at(self, space_id):
        """``addedAt`` of this user's member row; ``None`` when unreadable."""
        from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
        from ..directory import current_member_added_at

        try:
            return current_member_added_at(self._fs.members(space_id), self._owner)
        except OrgFsError:
            return None

    def _removal_log(self):
        if self._removals is None:
            from ..service import OrgNetworkError

            raise OrgNetworkError("MEMBERSHIP_NOT_INITIALIZED", "Tailnet sidecar unavailable.")
        return self._removals

    def _pending_self_leave_owners(self, tailnet_id):
        return self._removal_log().pending_self_leaves(
            self._bind_scope(Scope(local_scope_id=tailnet_id))
        )

    def _removal(self, org, user, **options):
        from ..request.store import MailboxStoreError, mailbox_space_lock
        from ..service import OrgNetworkError

        space = self._require_space(org)
        try:
            with mailbox_space_lock(self._home, space.space_id):
                return self._remove_serialized(org, user, space=space, **options)
        except MailboxStoreError as error:
            raise OrgNetworkError("AUTHORITY_UNREACHABLE", "Could not resolve the seat journal. Retry removal.") from error

    def _remove_serialized(
        self,
        org,
        user,
        *,
        space,
        confirmed=False,
        operation_id=None,
        device_ids=None,
        process_leave=False,
        project_devices=None,
    ):
        from ..create.sub_org import (
            effective_tailnet_id,
            sub_org_binding,
            sub_org_removal,
        )
        from ..service import OrgNetworkError

        from ..request.invitations.ledger import close_invitations
        from ..request.store import existing_seat_issuances
        from .seat_fence import withdraw_seat_grants
        parent_org, _ = sub_org_binding(
            self._fs, self._home, org, space_id=space.space_id
        )
        resolved_tailnet_id = effective_tailnet_id(
            self._fs, self._home, org, space_id=space.space_id
        )
        target = self._resolve_leave_target(
            org,
            space_id=space.space_id,
            parent_org=parent_org,
            tailnet_id=resolved_tailnet_id,
        )
        tailnet_id = target.tailnet_id or resolved_tailnet_id
        port = self._tailnet_port()

        def grants():
            return list(existing_seat_issuances(self._home, space.space_id, tailnet_id, user.removeprefix("user:")))

        def upper():
            self._remove_orgfs_member(org, space.space_id, user)

        def close_links(removal_id):
            close_invitations(
                self._home, space.space_id, user, removal_id,
                now_ms=int(self._now().timestamp() * 1000), leave=process_leave and not target.owns_network,
            )

        def child_upper():
            close_links(operation_id)
            rows = grants()
            if rows:
                withdraw_seat_grants(
                    self._home, port, target, rows, now_ms=int(self._now().timestamp() * 1000),
                )
            upper()

        def member_seat():
            principal = directory_owner_principal(user)
            acl = self._require_acl_space(org)
            return {
                sid: {
                    member.user: member.added_at
                    for member in self._fs.members(sid)
                    if directory_owner_principal(member.user) == principal
                }
                for sid in (space.space_id, acl.space_id)
            }

        def seat_snapshot():
            from ..binding import resolve_org_acl_space

            acl, _ = resolve_org_acl_space(self._fs, org)
            if acl is None:
                return None
            principal = directory_owner_principal(user)
            return {
                sid: {
                    member.user: member.added_at
                    for member in self._fs.members(sid)
                    if directory_owner_principal(member.user) == principal
                }
                for sid in (space.space_id, acl.space_id)
            }

        if not target.owns_network:
            self.require_roster_write_authority(org, space.space_id)
            if process_leave:
                child_upper()
                receipt = port.revoke_devices(
                    target,
                    ConfirmedDevices(
                        device_ids=(),
                        expected_revision=0,
                        authority_device_id="",
                        target_identity_digests={},
                        target_key_digests=(),
                        reason="self-leave",
                        confirmed=True,
                    ),
                    Op(operation_id=operation_id),
                )
                return {
                    "operationId": receipt.operation_id,
                    "tailnetId": tailnet_id,
                    "owner": user.removeprefix("user:"),
                    "deviceIds": [],
                    "phase": "complete",
                    "confirmed": True,
                    "tailnetUnchanged": receipt.tailnet_unchanged,
                }
            return sub_org_removal(
                home=self._home,
                org=org,
                space_id=space.space_id,
                tailnet_id=tailnet_id,
                user=user,
                confirmed=confirmed,
                upper=child_upper,
                self_leave=False,
                operation_id=operation_id,
                device_ids=device_ids,
                member_seat=member_seat,
            )

        selected_device_ids: tuple[str, ...] | None = None
        confirm_device_ids: tuple[str, ...] | None = None
        if not process_leave:
            if not confirmed and device_ids is not None:
                if (
                    not isinstance(device_ids, list)
                    or not device_ids
                    or any(not isinstance(device, str) or not device.strip() for device in device_ids)
                ):
                    raise OrgNetworkError(
                        ipc_errors.INVALID_ARGUMENT,
                        "deviceIds must be a non-empty list of device IDs.",
                    )
                selected_device_ids = tuple(device_ids)
            elif confirmed:
                if (
                    not isinstance(operation_id, str)
                    or not operation_id
                    or not isinstance(device_ids, list)
                    or any(not isinstance(device, str) for device in device_ids)
                ):
                    raise OrgNetworkError(
                        "REMOVAL_CONFIRMATION_STALE",
                        "Removal confirmation is stale or incomplete; re-run preview and confirm its exact targets.",
                    )
                confirm_device_ids = tuple(device_ids)

        rows = grants()
        request = RevokeRequest(
            owner=user,
            selected_device_ids=selected_device_ids,
            reason="self-leave" if process_leave else "operator-removal",
            document_confirmed=process_leave,
            seat_fence_pending=bool(rows),
        )

        log = self._removal_log()

        def prepare(request):
            return log.prepare_revoke(
                target,
                request,
                confirmed=True if process_leave else confirmed,
                operation_id=None if process_leave else operation_id,
                device_ids=None if process_leave else confirm_device_ids,
                seat_snapshot=seat_snapshot(),
                local_device=self._node_id,
                operator=self._owner,
                track_projection=(project_devices is not None),
                require_seat=True,
                deadline=self._membership_deadline("membership-status"),
            )

        try:
            self._prepare_tailnet()
            plan = prepare(request)
            if plan.phase == "complete":
                if plan.pending_projection:
                    projected_seat = seat_snapshot()
                    if project_devices is None or projected_seat is None:
                        raise OrgNetworkError(
                            "REMOVAL_CONFIRMATION_STALE",
                            "Removal confirmation is stale or incomplete; re-run preview and confirm its exact targets.",
                        )
                    project_devices(space.space_id, plan.to_public_dict())
                    ack_seat = seat_snapshot()
                    if ack_seat is None:
                        raise OrgNetworkError(
                            "REMOVAL_CONFIRMATION_STALE",
                            "Removal confirmation is stale or incomplete; re-run preview and confirm its exact targets.",
                        )
                    projected = log.mark_revoke_projected(
                        target,
                        plan,
                        seat_snapshot=ack_seat,
                        local_device=self._node_id,
                        operator=self._owner,
                        deadline=self._membership_deadline("membership-status"),
                    )
                    return projected.to_public_dict()
                return plan.to_public_dict()
            if plan.phase not in ("orgfs-pending", "tailnet-pending"):
                return plan.to_public_dict()
            if plan.selected_device_ids is None or not plan.remaining_device_ids:
                close_links(plan.operation_id)
            if plan.phase == "orgfs-pending" and plan.needs_upper_write:
                if rows:
                    revision = withdraw_seat_grants(
                        self._home, port, target, rows, planned=plan.device_ids,
                        now_ms=int(self._now().timestamp() * 1000), removal_id=plan.operation_id,
                    )
                    plan = prepare(replace(request, seat_fence_pending=False, seat_fence_revision=revision))
                    if plan.phase != "orgfs-pending" or not plan.needs_upper_write:
                        raise OrgNetworkError("REMOVAL_CONFIRMATION_STALE", "Seat removal changed while settling invitations.")
                upper()
            upper_receipt = "preserved" if plan.selected_device_ids is not None else "committed"
            receipt = log.commit_revoke(
                target,
                plan,
                upper_receipt=upper_receipt,
                local_device=self._node_id,
                operator=self._owner,
                seat_snapshot=seat_snapshot(),
                deadline=self._membership_deadline("member-revoke"),
            )
            if receipt.pending_projection:
                projected_seat = seat_snapshot()
                if project_devices is None or projected_seat is None:
                    raise OrgNetworkError(
                        "REMOVAL_CONFIRMATION_STALE",
                        "Removal confirmation is stale or incomplete; re-run preview and confirm its exact targets.",
                    )
                project_devices(space.space_id, receipt.to_public_dict())
                ack_seat = seat_snapshot()
                if ack_seat is None:
                    raise OrgNetworkError(
                        "REMOVAL_CONFIRMATION_STALE",
                        "Removal confirmation is stale or incomplete; re-run preview and confirm its exact targets.",
                    )
                receipt = log.mark_revoke_projected(
                    target,
                    receipt,
                    seat_snapshot=ack_seat,
                    local_device=self._node_id,
                    operator=self._owner,
                    deadline=self._membership_deadline("membership-status"),
                )
            return receipt.to_public_dict()
        except TailnetError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error
