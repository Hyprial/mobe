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
"""Org lifecycle operations over the injected tailnet port and transitional hooks."""
from __future__ import annotations

from collections.abc import Mapping
import uuid

from mobe.core.edge.services.forwarding.membership import (
    RemovalJournal,
    attach,
    detach,
    revoke,
)
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.runtime.ports import (
    AllLocal,
    AuthoritySeed,
    Binding,
    Op,
    RedeemInvite,
    ResumeReceipt,
    RootSpace,
    SubSpace,
    TailnetError,
    UserCell,
)
from mobe.identity import directory_owner_principal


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

    def _status_deadline(self, deadline=None):
        bound = self._membership_timeout if deadline is None else deadline
        if self._join_budget is not None:
            return self._join_budget.remaining("membership-status", bound)
        return bound

    def _tailnet_raw_call(self, op, params):
        if op == "membership-status":
            if self._tailnet is None:
                raise ForwardingSidecarError("Tailnet sidecar unavailable.", code="MEMBERSHIP_NOT_INITIALIZED")
            self._prepare_tailnet()
            selection = self._bind_scope(RootSpace(params["tailnetId"])) if params.get("tailnetId") else AllLocal()
            snapshot = self._tailnet.status(selection, deadline=self._status_deadline())
            if snapshot.source == "unavailable":
                raise ForwardingSidecarError("Tailnet sidecar unavailable.", code="MEMBERSHIP_NOT_INITIALIZED")
            return snapshot.to_dict()
        if self._membership_request is None:
            raise ForwardingSidecarError(
                "Tailnet sidecar unavailable.",
                code="MEMBERSHIP_NOT_INITIALIZED",
            )
        return self._membership_request(op, params)

    def _tailnet_call(self, op, params):
        from ..service import OrgNetworkError

        try:
            return self._tailnet_raw_call(op, params)
        except TailnetError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error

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
            bound = self._status_deadline(deadline)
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
                SubSpace(
                    space_id=space.space_id,
                    root_space_id=sub_context.tailnet_id,
                    parent_space_id=sub_context.parent_space_id,
                )
            )
            seed = AuthoritySeed()
        else:
            binding = port.bind(RootSpace(space_id=space.space_id))
            roster = self._owner_cell_roster(space.name.removeprefix("group-"))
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
                SubSpace(space_id=resolved_space_id, root_space_id=tailnet_id)
            )
        return self._bind_scope(RootSpace(space_id=resolved_space_id))

    def _resolve_leave_target(
        self,
        org,
        *,
        space_id=None,
        parent_org=None,
        tailnet_id=None,
        kind=None,
    ) -> Binding:
        if kind == "personal":
            uid = space_id or self._owner
            return self._bind_scope(UserCell(uid=uid))
        if (
            parent_org is None
            and tailnet_id is None
            and space_id is not None
            and kind is None
        ):
            from ..create.sub_org import effective_tailnet_id, sub_org_binding

            parent_org, _ = sub_org_binding(
                self._fs, self._home, org, space_id=space_id
            )
            tailnet_id = effective_tailnet_id(
                self._fs, self._home, org, space_id=space_id
            )
        if kind == "sub" or (
            parent_org is not None and space_id is not None and tailnet_id == space_id
        ):
            if space_id is not None and tailnet_id is not None and tailnet_id != space_id:
                return self._bind_scope(
                    SubSpace(space_id=space_id, root_space_id=tailnet_id)
                )
            fallback_id = tailnet_id or space_id or ""
            return Binding(
                kind="sub",
                local_scope_id=space_id or fallback_id,
                network_owner_id=fallback_id,
                tailnet_id=fallback_id,
                owns_network=False,
            )
        if parent_org is not None or (
            tailnet_id is not None and space_id is not None and tailnet_id != space_id
        ):
            return self._bind_scope(
                SubSpace(
                    space_id=space_id or "",
                    root_space_id=tailnet_id or "",
                )
            )
        effective = space_id if isinstance(space_id, str) and space_id else (tailnet_id or "")
        return self._bind_scope(RootSpace(space_id=effective))

    def _detach_tailnet(
        self,
        target: Binding,
        *,
        operation_id,
        other_tailnet_ids=(),
        clear_local_state=None,
    ):
        from ..service import OrgNetworkError

        rebuild = getattr(self, "_detach_zenoh", None)
        if rebuild is None:

            def rebuild(_tailnet_id):
                return None

        def _run():
            return detach(
                target,
                operation_id=operation_id,
                rpc=self._tailnet_raw_call,
                rebuild_zenoh=rebuild,
                other_tailnet_ids=other_tailnet_ids,
                clear_local_state=clear_local_state,
            )

        runner = getattr(self, "_run_detach", None)
        try:
            if (
                callable(runner)
                and target.kind == "root"
                and target.owns_network
                and target.tailnet_id
                and not any(
                    other == target.tailnet_id
                    for other in other_tailnet_ids
                    if other is not None
                )
            ):
                return runner(_run, tailnetId=target.tailnet_id)
            return _run()
        except TailnetError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error

    def _join_deadline(self, leg: str) -> float | None:
        bound = getattr(self, "_membership_timeout", None)
        if self._join_budget is not None:
            return self._join_budget.remaining(leg, bound)
        return bound

    def _announce_deadline(self, before_announce=None) -> float | None:
        budget = before_announce() if before_announce is not None else None
        bound = (
            float(budget)
            if isinstance(budget, (int, float)) and not isinstance(budget, bool)
            else None
        )
        limit = getattr(self, "_membership_timeout", None)
        if bound is not None:
            return bound if limit is None else min(bound, limit)
        return self._join_deadline("member-announce")

    def _join_operation_id(self, parsed, prefix: str) -> str:
        tailnet = getattr(parsed, "tailnet", None)
        invite_id = tailnet.get("inviteId") if isinstance(tailnet, Mapping) else None
        if isinstance(invite_id, str) and invite_id.strip():
            return f"{prefix}-{invite_id.strip()}"
        return f"{prefix}-{uuid.uuid4().hex}"

    def _resolve_join_target(self, parsed) -> Binding:
        from ..create.sub_org import link_tailnet_id

        tailnet_id = link_tailnet_id(parsed)
        space_id = getattr(parsed, "space_id", None)
        if isinstance(space_id, str) and space_id and space_id != tailnet_id:
            return self._bind_scope(
                SubSpace(space_id=space_id, root_space_id=tailnet_id)
            )
        return self._bind_scope(RootSpace(space_id=tailnet_id))

    def _redeem_tailnet(self, parsed, *, target=None):
        from ..service import OrgNetworkError

        if target is None:
            target = self._resolve_join_target(parsed)
        if parsed.tailnet is None:
            return None
        try:
            self._prepare_tailnet()
            return self._tailnet_port().join(
                target,
                RedeemInvite(invite=parsed.tailnet, announce=False),
                Op(
                    operation_id=self._join_operation_id(parsed, "redeem"),
                    deadline=self._join_deadline("invite-redeem"),
                ),
            )
        except TailnetError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error

    def _attach_tailnet(
        self, parsed, *, resuming=False, on_redeemed=None, before_announce=None
    ):
        from ..service import OrgNetworkError

        target = self._resolve_join_target(parsed)
        port = self._tailnet_port()
        tailnet = parsed.tailnet
        try:
            if not resuming and tailnet is not None:
                receipt = self._redeem_tailnet(parsed, target=target)
                if on_redeemed is not None:
                    on_redeemed()
                deadline = self._announce_deadline(before_announce)
                return port.announce_join(receipt, address=self._own_address(), deadline=deadline)
            self._prepare_tailnet()
            deadline = self._announce_deadline(before_announce)
            return port.join(
                target,
                ResumeReceipt(
                    invite_id=tailnet.get("inviteId") if tailnet else None,
                    expected_stage="complete",
                    announce=True,
                    address=self._own_address(),
                ),
                Op(operation_id=self._join_operation_id(parsed, "resume"), deadline=deadline),
            )
        except TailnetError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error

    def _connect_tailnet_peers(self, target: Binding, *, peers_reader=None):
        from ..service import OrgNetworkError

        reader = peers_reader if peers_reader is not None else self._tailnet_candidates
        try:
            return attach(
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
        from ..create.sub_org import effective_tailnet_id

        space_id = self._require_space(org).space_id
        tailnet_id = effective_tailnet_id(self._fs, self._home, org, space_id=space_id)
        if tailnet_id != space_id:
            return self._connect_tailnet_peers(
                self._bind_scope(SubSpace(space_id=space_id, root_space_id=tailnet_id))
            )
        return self._connect_tailnet_peers(self._bind_scope(RootSpace(space_id=tailnet_id)))

    def _tailnet_candidates(self, tailnet_id=None):
        from ..service import OrgNetworkError

        try:
            self._prepare_tailnet()
            return self._tailnet_port().candidates(
                tailnet_id=tailnet_id,
                deadline=self._status_deadline(),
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

    def _pending_self_leave_owners(self, tailnet_id):
        journal = RemovalJournal(
            self._home,
            self._tailnet_raw_call,
            local_device=self._node_id,
            operator=self._owner,
        )
        return journal.pending_self_leaves(tailnet_id)

    def _removal(
        self,
        org,
        user,
        *,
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

        space = self._require_space(org)
        parent_org, _ = sub_org_binding(
            self._fs, self._home, org, space_id=space.space_id
        )
        tailnet_id = effective_tailnet_id(
            self._fs, self._home, org, space_id=space.space_id
        )
        target = self._resolve_leave_target(
            org, space_id=space.space_id, parent_org=parent_org, tailnet_id=tailnet_id,
        )
        tailnet_id = target.tailnet_id
        journal = RemovalJournal(
            self._home,
            self._tailnet_raw_call,
            local_device=self._node_id,
            operator=self._owner,
        )

        def upper():
            from ..service import OrgNetworkError

            try:
                admission = None
                if target.kind == "sub" and target.local_scope_id != tailnet_id:
                    admission = self._tailnet_port().child_admission(target, user.removeprefix("user:"))
                self._remove_orgfs_member(org, space.space_id, user)
                if admission is not None:
                    self._tailnet_port().withdraw_invitation(tailnet_id, *admission)
            except TailnetError as error:
                raise OrgNetworkError(error.code, str(error), error.details) from error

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

        if not (target.kind == "root" and target.owns_network):
            self.require_roster_write_authority(org, space.space_id)
            if process_leave:
                upper()
                receipt = revoke(target, (), operation_id=uuid.uuid4().hex)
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
                upper=upper,
                self_leave=False,
                operation_id=operation_id,
                device_ids=device_ids,
                member_seat=member_seat,
            )

        def can_replay_upper():
            return not any(member_seat().values())

        def project(receipt):
            project_devices(space.space_id, receipt)

        try:
            if process_leave:
                return journal.remove(
                    tailnet_id,
                    user,
                    confirmed=True,
                    document_confirmed=True,
                    upper=upper,
                    reason="self-leave",
                    can_replay_upper=can_replay_upper,
                    member_seat=member_seat,
                    target=target,
                )
            return journal.remove(
                tailnet_id,
                user,
                confirmed=confirmed,
                upper=upper,
                reason="operator-removal",
                operation_id=operation_id,
                device_ids=device_ids,
                can_replay_upper=can_replay_upper,
                member_seat=member_seat,
                project_devices=project if project_devices is not None else None,
                target=target,
            )
        except TailnetError as error:
            from ..service import OrgNetworkError

            raise OrgNetworkError(error.code, str(error), error.details) from error
