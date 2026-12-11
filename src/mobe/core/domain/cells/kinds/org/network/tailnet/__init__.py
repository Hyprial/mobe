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
"""Org lifecycle operations over the sidecar's explicit membership API."""
from __future__ import annotations

import uuid

from mobe.core.edge.services.forwarding.membership import (
    RemovalJournal,
    attach,
    detach,
    resolve,
    revoke,
)
from mobe.core.edge.services.forwarding.membership.migration import initialize_once
from mobe.core.edge.services.forwarding.membership.projection import candidates
from mobe.core.edge.services.forwarding.membership.settings import tailnet_settings
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.identity import directory_owner_principal


class TailnetLifecycle:
    def _tailnet_raw_call(self, op, params):
        if self._membership_request is None:
            raise ForwardingSidecarError('Tailnet sidecar unavailable.', code='MEMBERSHIP_NOT_INITIALIZED')
        return self._membership_request(op, params)

    def _tailnet_call(self, op, params):
        from ..service import OrgNetworkError
        try:
            return self._tailnet_raw_call(op, params)
        except ForwardingSidecarError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error

    def _ensure_new_tailnet(self, space):
        from ..service import OrgNetworkError
        try:
            self._initialize_new_tailnet(space)
        except ForwardingSidecarError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error

    def _initialize_new_tailnet(self, space):
        # An unknown filtered tailnet is MEMBERSHIP_NOT_INITIALIZED in v6.
        # Enumerate the store to distinguish first creation from a failed store.
        status = self._tailnet_call('membership-status', {})
        if any(item['tailnetId'] == space.space_id for item in status['tailnets']):
            return
        record = self._require_device_record()
        address = self._own_address()
        if not address:
            raise ForwardingSidecarError('Local address not ready.', code='AUTHORITY_UNREACHABLE')
        roster = self._owner_cell_roster(space.name.removeprefix('group-'))
        members = self._seed_members(roster, record, address)
        authority_member = next(
            member for member in members if member['deviceId'] == record.device_id
        )
        authority = {
            key: authority_member[key]
            for key in ('owner', 'deviceId', 'masterPublic', 'serverPublic', 'address')
        } | {'controlPort': tailnet_settings(self._home)['controlPort']}
        params = {'operationId': 'create-' + space.space_id, 'tailnetId': space.space_id,
                  'authority': authority, 'members': members,
                  'migration': {'source': 'new', 'sourceDigest': '', 'completed': True}}
        initialize_once(self._home, params, self._tailnet_raw_call, initialized=False)
        self._announce_tailnet(space.space_id)

    def _owner_cell_roster(self, org):
        callback = getattr(self, '_read_owner_cell_roster', None)
        return callback(org) if callback is not None else None

    @staticmethod
    def _seed_members(roster, record, address):
        if not isinstance(roster, dict):
            roster = {}
        members = []
        invalid_devices = []
        for entry in roster.values():
            if not isinstance(entry, dict):
                continue
            owner = str(entry.get('username') or '').removeprefix('user:')
            for device in entry.get('devices') or ():
                if not isinstance(device, dict) or not (device.get('serverPublic') or device.get('publicKey')):
                    continue
                device_id = str(device.get('deviceUid') or '')
                if owner == record.owner and not any(
                    item['deviceId'] == record.device_id for item in members
                ):
                    device_id = record.device_id
                master_public = str(device.get('masterPublic') or '')
                server_public = str(device.get('serverPublic') or device.get('publicKey') or '')
                if owner == record.owner and device_id == record.device_id:
                    master_public = record.client_public
                    server_public = record.server_public
                elif not master_public or not server_public or master_public == server_public:
                    invalid_devices.append(device_id or 'unknown')
                    continue
                members.append({
                    'owner': owner,
                    'deviceId': device_id,
                    'masterPublic': master_public,
                    'serverPublic': server_public,
                    'address': address if device_id == record.device_id else str(device.get('address') or ''),
                    'clientPublicByServer': {}, 'state': 'active', 'revision': 1,
                })
        if invalid_devices:
            raise ForwardingSidecarError(
                'Owner roster device is missing distinct authoritative client/server keys.',
                code='MEMBER_CONFLICT',
                details={'deviceIds': sorted(invalid_devices)},
            )
        if not members:
            members = [{
                'owner': record.owner, 'deviceId': record.device_id,
                'masterPublic': record.client_public, 'serverPublic': record.server_public,
                'address': address, 'clientPublicByServer': {}, 'state': 'active', 'revision': 1,
            }]
        return members

    def _resolve_membership_target(self, org, *, space_id=None):
        from ..create.sub_org import effective_tailnet_id, sub_org_binding
        resolved_space_id = space_id if space_id is not None else self._require_space(org).space_id
        parent_org, _ = sub_org_binding(self._fs, self._home, org, space_id=resolved_space_id)
        tailnet_id = effective_tailnet_id(self._fs, self._home, org, space_id=resolved_space_id)
        return resolve(org, space_id=resolved_space_id, parent_org=parent_org, tailnet_id=tailnet_id)

    def _resolve_leave_target(
        self,
        org,
        *,
        space_id=None,
        parent_org=None,
        tailnet_id=None,
        kind=None,
    ):
        if kind == 'personal':
            return resolve('personal', space_id=space_id, kind='personal')
        if parent_org is None and tailnet_id is None and space_id is not None and kind is None:
            from ..create.sub_org import effective_tailnet_id, sub_org_binding
            parent_org, _ = sub_org_binding(self._fs, self._home, org, space_id=space_id)
            tailnet_id = effective_tailnet_id(self._fs, self._home, org, space_id=space_id)
        if kind == 'sub' or (parent_org is not None and space_id is not None and tailnet_id == space_id):
            return resolve(org, kind='sub', tailnet_id=tailnet_id)
        return resolve(org, space_id=space_id, parent_org=parent_org, tailnet_id=tailnet_id, kind=kind)

    def _detach_tailnet(
        self,
        target,
        *,
        operation_id,
        other_tailnet_ids=(),
        clear_local_state=None,
    ):
        from ..service import OrgNetworkError

        rebuild = getattr(self, '_detach_zenoh', None)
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

        runner = getattr(self, '_run_detach', None)
        try:
            if (
                callable(runner)
                and target.network_owned
                and target.tailnet_id is not None
                and not any(
                    other == target.tailnet_id
                    for other in other_tailnet_ids
                    if other is not None
                )
            ):
                return runner(_run, tailnetId=target.tailnet_id)
            return _run()
        except ForwardingSidecarError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error

    @staticmethod
    def _resolve_join_target(parsed):
        from ..create.sub_org import link_tailnet_id
        return resolve(space_id=link_tailnet_id(parsed), kind='root')

    def _redeem_tailnet(self, parsed):
        from ..service import OrgNetworkError
        target = self._resolve_join_target(parsed)
        try:
            return attach(
                target,
                invite=parsed.tailnet,
                home=self._home,
                rpc=self._tailnet_raw_call,
            )
        except ForwardingSidecarError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error

    def _attach_tailnet(self, parsed, *, resuming=False, on_redeemed=None, before_announce=None):
        from ..service import OrgNetworkError
        target = self._resolve_join_target(parsed)

        def _do_announce(tailnet_id):
            if before_announce is not None:
                before_announce()
            return self._announce_tailnet(tailnet_id)

        try:
            return attach(
                target,
                invite=parsed.tailnet,
                home=self._home,
                rpc=self._tailnet_raw_call,
                resuming=resuming,
                on_redeemed=on_redeemed,
                announce=_do_announce,
            )
        except ForwardingSidecarError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error

    def _connect_tailnet_peers(self, target, *, peers_reader=None):
        from ..service import OrgNetworkError
        reader = peers_reader if peers_reader is not None else self._tailnet_candidates
        try:
            return attach(
                target,
                invite=None,
                resuming=True,
                peers=reader,
                map_peer=lambda peer, address: self._require_map_peer()(peer, address),
                redial=self._request_redial,
            )
        except ForwardingSidecarError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error

    def _connect_join_peers(self, link):
        return self._connect_tailnet_peers(self._resolve_join_target(link))

    def _connect_org_peers(self, org):
        from ..create.sub_org import effective_tailnet_id
        space_id = self._require_space(org).space_id
        tailnet_id = effective_tailnet_id(self._fs, self._home, org, space_id=space_id)
        return self._connect_tailnet_peers(resolve(space_id=tailnet_id, kind='root'))

    def _announce_tailnet(self, tailnet_id):
        return self._tailnet_call('member-announce', {
            'operationId': uuid.uuid4().hex, 'tailnetId': tailnet_id,
            'address': self._own_address() or '', 'clientPublicByServer': {}})

    def _tailnet_candidates(self, tailnet_id=None):
        record = self._require_device_record()
        status = self._tailnet_call('membership-status', {'tailnetId': tailnet_id} if tailnet_id else {})
        return candidates(status, master_public=record.client_public, device_id=record.device_id)

    def _own_member_added_at(self, space_id):
        """``addedAt`` of this user's member row; ``None`` when unreadable."""
        from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
        from ..directory import current_member_added_at
        try:
            return current_member_added_at(self._fs.members(space_id), self._owner)
        except OrgFsError:
            return None

    def _pending_self_leave_owners(self, tailnet_id):
        journal = RemovalJournal(self._home, self._tailnet_raw_call,
                                 local_device=self._node_id, operator=self._owner)
        return journal.pending_self_leaves(tailnet_id)

    def _removal(self, org, user, *, confirmed=False,
                 operation_id=None, device_ids=None, process_leave=False, project_devices=None):
        from ..create.sub_org import effective_tailnet_id, sub_org_binding, sub_org_removal
        space = self._require_space(org)
        parent_org, _ = sub_org_binding(self._fs, self._home, org, space_id=space.space_id)
        tailnet_id = effective_tailnet_id(self._fs, self._home, org, space_id=space.space_id)
        if parent_org is not None and tailnet_id == space.space_id:
            target = resolve(org, kind='sub', tailnet_id=tailnet_id)
        else:
            target = resolve(org, space_id=space.space_id, parent_org=parent_org, tailnet_id=tailnet_id)
        assert target.tailnet_id is not None
        tailnet_id = target.tailnet_id
        journal = RemovalJournal(self._home, self._tailnet_raw_call,
                                 local_device=self._node_id, operator=self._owner)
        def upper():
            self._remove_orgfs_member(org, space.space_id, user)

        def member_seat():
            principal = directory_owner_principal(user)
            acl = self._require_acl_space(org)
            return {
                space_id: {member.user: member.added_at for member in self._fs.members(space_id)
                           if directory_owner_principal(member.user) == principal}
                for space_id in (space.space_id, acl.space_id)
            }

        if not target.network_owned:
            self.require_roster_write_authority(org, space.space_id)
            if process_leave:
                upper()
                receipt = revoke(target, (), operation_id=uuid.uuid4().hex)
                return {'operationId': receipt.operation_id, 'tailnetId': tailnet_id,
                        'owner': user.removeprefix('user:'), 'deviceIds': [],
                        'phase': 'complete', 'confirmed': True, 'tailnetUnchanged': receipt.tailnet_unchanged}
            return sub_org_removal(home=self._home, org=org, space_id=space.space_id,
                                   tailnet_id=tailnet_id, user=user, confirmed=confirmed,
                                   upper=upper, self_leave=False, operation_id=operation_id,
                                   device_ids=device_ids, member_seat=member_seat)

        def can_replay_upper():
            return not any(member_seat().values())

        def project(receipt):
            project_devices(space.space_id, receipt)

        try:
            if process_leave:
                return journal.remove(tailnet_id, user, confirmed=True, document_confirmed=True,
                                      upper=upper, reason='self-leave',
                                      can_replay_upper=can_replay_upper, member_seat=member_seat,
                                      target=target)
            return journal.remove(tailnet_id, user, confirmed=confirmed, upper=upper,
                                  reason='operator-removal',
                                  operation_id=operation_id, device_ids=device_ids,
                                  can_replay_upper=can_replay_upper, member_seat=member_seat,
                                  project_devices=project if project_devices is not None else None,
                                  target=target)
        except ForwardingSidecarError as error:
            from ..service import OrgNetworkError
            raise OrgNetworkError(error.code, str(error), error.details) from error
