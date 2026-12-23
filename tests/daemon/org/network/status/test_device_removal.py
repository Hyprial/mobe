"""Device selection with real OrgFS/journal and an explicit sidecar double.

OC3 keeps membership authority in the org-cell roster. Selected-device removal
preserves both OrgFS memberships even when it revokes the final device.
Unfiltered removal clears both memberships even when no active devices remain.
"""
# ruff: noqa: F811
from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
import json

import pytest

from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from tests.daemon.org.network.test_org_lifecycle import (
    BOB, OWNER, _acl_member_users, _member_users, _service, home, runtime,
)
from tests.support.tailnet_membership import confirmation, member

__all__ = ['home', 'runtime']
ORG = 'group-devices'
USER = 'user:' + BOB


def setup(runtime, home, devices=('b1', 'b2')):
    service = _service(runtime, home)
    created = service.create(ORG)
    runtime.facade.invite(created["spaceId"], USER, "rw")
    runtime.facade.invite(created["aclSpaceId"], USER, "ro")
    table = runtime.membership_sidecar.tailnets[created['spaceId']]
    for device in devices:
        table['members'][device] = member(BOB, device)
    return service, table


def assert_member(runtime, home, present=True):
    assert (USER in _member_users(runtime, ORG)) is present
    assert (USER in _acl_member_users(runtime, ORG)) is present


@pytest.mark.parametrize('shape', [
    'missing', 'null', 'empty', 'normal', 'owner', 'deviceId', 'state', 'unknown-state',
    'revision', 'role', 'authorityDeviceId',
])
def test_removal_requires_a_complete_membership_read(runtime, home, shape):
    from mobe.core.edge.api.request_catalog.org import ORG_BINDINGS
    from mobe.core.edge.api.request_catalog.registry import MethodRegistry
    from mobe.core.runtime.ports import Scope
    from mobe.kernel import DaemonRequestError
    from tests.daemon.org.network.test_org_lifecycle import _IpcApp

    _, table = setup(runtime, home, devices=() if shape == 'empty' else ('b1',))
    sidecar = runtime.membership_sidecar

    def read(op, params, **kwargs):
        result = sidecar.membership_request(op, params, **kwargs)
        if op == 'membership-status':
            row, = result['tailnets']
            if shape == 'missing':
                del row['members']
            elif shape in ('null', 'empty'):
                row['members'] = None if shape == 'null' else []
            elif shape in ('revision', 'role', 'authorityDeviceId'):
                row.pop('authorityDeviceIds', None)
                del row[shape]
            elif shape != 'normal':
                target = next(m for m in row['members'] if m['deviceId'] == 'b1')
                if shape == 'unknown-state':
                    target['state'] = 'unknown'
                else:
                    del target[shape]
        return result

    service = _service(runtime, home, membership_request=read)
    root = table['tailnetId']
    port = service._tailnet_port()
    snapshot = port.status(port.bind(Scope(root)))
    assert bool(snapshot.tailnet(root).members) == (shape not in ('missing', 'null', 'empty'))
    if shape not in ('empty', 'normal'):
        with pytest.raises(OrgNetworkError) as refused:
            service.remove(ORG, USER)
        assert refused.value.code == 'INVALID_STATUS'
        app = _IpcApp(runtime, home, owner=OWNER)
        app._tailnet_service = port
        with pytest.raises(DaemonRequestError) as wire:
            MethodRegistry.from_bindings(ORG_BINDINGS).invoke(app, 'org.remove', {'org': ORG, 'user': USER})
        assert wire.value.code == 'INVALID_STATUS'
        assert not list((home / 'tailnet/removals').glob('*.json'))
        assert_member(runtime, home)
    else:
        preview = service.remove(ORG, USER)
        assert preview['deviceIds'] == ([] if shape == 'empty' else ['b1'])
        done = service.remove(ORG, USER, confirmed=True, **confirmation(preview))
        assert done['phase'] == 'complete'
        assert_member(runtime, home, present=False)
    assert sum(op == 'member-revoke' for op, _ in sidecar.calls) == int(shape == 'normal')


@pytest.mark.parametrize('stage', ['confirmation', 'projection'])
def test_incomplete_status_stops_removal_until_read_recovers(runtime, home, stage):
    _, table = setup(runtime, home)
    sidecar = runtime.membership_sidecar
    projected = []
    damaged = False

    def read(op, params, **kwargs):
        result = sidecar.membership_request(op, params, **kwargs)
        if op == 'membership-status' and damaged:
            row, = result['tailnets']
            if stage == 'confirmation':
                del row['revision']
            elif table['members']['b1']['state'] == 'tombstone':
                del row['members']
        return result

    def project(sid, receipt):
        projected.append(receipt['operationId'])

    service = _service(runtime, home, membership_request=read)
    preview = service.remove(ORG, USER, device_ids=['b1'], project_devices=project)
    path, = (home / 'tailnet/removals').glob('*.json')
    before = path.read_bytes()
    damaged = True
    with pytest.raises(OrgNetworkError) as refused:
        service.remove(ORG, USER, confirmed=True, **confirmation(preview), project_devices=project)
    assert refused.value.code == 'INVALID_STATUS' and not projected
    assert_member(runtime, home)
    if stage == 'confirmation':
        assert path.read_bytes() == before
        assert not any(op == 'member-revoke' for op, _ in sidecar.calls)
    else:
        assert table['members']['b1']['state'] == 'tombstone'
    damaged = False
    recovered = _service(runtime, home).remove(ORG, USER, confirmed=True, **confirmation(preview), project_devices=project)
    assert recovered['phase'] == 'complete' and projected == [preview['operationId']]
    assert sum(op == 'member-revoke' for op, _ in sidecar.calls) == 1


def test_selected_device_preserves_durable_group_directory_and_acl(runtime, home):
    service, table = setup(runtime, home)
    preview = service.remove(ORG, USER, device_ids=['b1'])
    assert preview['deviceIds'] == ['b1']
    assert preview['membershipAction'] == 'preserved'
    assert preview['remainingDeviceIds'] == ['b2']
    assert_member(runtime, home)
    service = _service(runtime, home)
    result = service.remove(ORG, USER, confirmed=True, **confirmation(preview))
    assert result['phase'] == 'complete'
    assert 'casdoorGroup' not in result
    assert result['membershipAction'] == 'preserved'
    assert table['members']['b1']['state'] == 'tombstone'
    assert table['members']['b2']['state'] == 'active'
    assert_member(runtime, home)
    journal = json.loads(next((home / 'tailnet/removals').glob('*.json')).read_text())
    assert journal['deviceIds'] == ['b1']
    assert journal['selectedDeviceIds'] == ['b1']


@pytest.mark.parametrize('devices,selection,code', [
    (('b1', 'b2'), ['absent'], 'DEVICE_NOT_FOUND'),
    (('b1', 'b2'), ['b1', 'absent'], 'DEVICE_NOT_FOUND'),
    (('b1', 'b2'), [], 'INVALID_ARGUMENT'),
    (('b1', 'b2'), 'b1', 'INVALID_ARGUMENT'),
    (('b1', 'b2'), [''], 'INVALID_ARGUMENT'),
    (('b1', 'b2'), [1], 'INVALID_ARGUMENT'),
])
def test_invalid_selection_has_no_membership_or_journal_mutation(runtime, home, devices, selection, code):
    service, table = setup(runtime, home, devices)
    before = json.dumps(table, sort_keys=True)
    with pytest.raises(OrgNetworkError) as refused:
        service.remove(ORG, USER, device_ids=selection)
    assert refused.value.code == code
    print(json.dumps({'selection': selection, 'code': refused.value.code, 'message': str(refused.value)}))
    assert json.dumps(table, sort_keys=True) == before
    assert_member(runtime, home)
    assert not list((home / 'tailnet/removals').glob('*.json'))


def test_selected_device_must_be_active_and_owned_by_user(runtime, home):
    service, table = setup(runtime, home)
    table['members']['b1']['state'] = 'tombstone'
    for device in ('b1', 'node-a'):
        with pytest.raises(OrgNetworkError) as refused:
            service.remove(ORG, USER, device_ids=[device])
        assert refused.value.code == 'DEVICE_NOT_FOUND'
    assert_member(runtime, home)


@pytest.mark.parametrize('devices', [('b1',), ('b1', 'b2')])
def test_removing_all_selected_devices_preserves_seat_until_explicit_exit(runtime, home, devices):
    service, table = setup(runtime, home, devices)
    preview = service.remove(ORG, USER, device_ids=list(devices))
    assert preview['remainingDeviceIds'] == []
    result = service.remove(ORG, USER, confirmed=True, **confirmation(preview))
    assert result['phase'] == 'complete'
    assert result['membershipAction'] == 'preserved'
    assert all(table['members'][device]['state'] == 'tombstone' for device in devices)
    assert_member(runtime, home)
    revision = table['revision']
    full = service.remove(ORG, USER)
    assert full['deviceIds'] == []
    done = service.remove(ORG, USER, confirmed=True, **confirmation(full))
    assert done['phase'] == 'complete'
    assert table['revision'] == revision
    assert_member(runtime, home, False)


def test_selection_change_supersedes_confirmation(runtime, home):
    service, table = setup(runtime, home)
    first = service.remove(ORG, USER, device_ids=['b1'])
    second = service.remove(ORG, USER, device_ids=['b2'])
    assert first['operationId'] != second['operationId']
    with pytest.raises(OrgNetworkError) as refused:
        service.remove(ORG, USER, confirmed=True, **confirmation(first))
    assert refused.value.code == 'REMOVAL_CONFIRMATION_STALE'
    assert table['members']['b1']['state'] == table['members']['b2']['state'] == 'active'
    assert_member(runtime, home)


def test_default_still_removes_all_devices_and_memberships(runtime, home):
    service, table = setup(runtime, home)
    preview = service.remove(ORG, USER)
    assert preview['deviceIds'] == ['b1', 'b2']
    assert 'selectedDeviceIds' not in preview
    assert 'membershipAction' not in preview
    result = service.remove(ORG, USER, confirmed=True, **confirmation(preview))
    assert 'casdoorGroup' not in result
    assert 'membershipAction' not in result
    assert table['members']['b1']['state'] == table['members']['b2']['state'] == 'tombstone'
    assert_member(runtime, home, False)


def test_multiple_devices_are_sorted_and_deduplicated(runtime, home):
    service, table = setup(runtime, home, ('b1', 'b2', 'b3'))
    preview = service.remove(ORG, USER, device_ids=['b2', 'b1', 'b2'])
    assert preview['deviceIds'] == ['b1', 'b2']
    result = service.remove(ORG, USER, confirmed=True, **confirmation(preview))
    assert result['remainingDeviceIds'] == ['b3']
    assert table['members']['b3']['state'] == 'active'
    assert_member(runtime, home)


def test_retry_after_unavailable_revoke_preserves_selection(runtime, home):
    service, table = setup(runtime, home)
    preview = service.remove(ORG, USER, device_ids=['b1'])
    runtime.membership_sidecar.failures['member-revoke'] = 'AUTHORITY_UNREACHABLE'
    with pytest.raises(OrgNetworkError):
        service.remove(ORG, USER, confirmed=True, **confirmation(preview))
    with pytest.raises(OrgNetworkError) as refused:
        service.remove(ORG, USER)
    assert refused.value.code == 'REMOVAL_CONFIRMATION_STALE'
    del runtime.membership_sidecar.failures['member-revoke']
    retried = _service(runtime, home).remove(
        ORG, USER, confirmed=True, **confirmation(preview))
    assert retried['deviceIds'] == ['b1']
    assert table['members']['b2']['state'] == 'active'
    assert_member(runtime, home)


def test_preview_recovers_a_committed_revoke_whose_reply_was_lost(runtime, home):
    from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
    service, table = setup(runtime, home)
    preview = service.remove(ORG, USER, device_ids=['b1'])
    original = service._tailnet._rpc._rpc

    def lose_reply(op, params, *, timeout=None):
        result = original(op, params, timeout=timeout)
        if op == 'member-revoke':
            raise ForwardingSidecarError('reply lost after commit', code='AUTHORITY_UNREACHABLE')
        return result

    service._tailnet._rpc._rpc = lose_reply
    with pytest.raises(OrgNetworkError) as lost:
        service.remove(ORG, USER, confirmed=True, **confirmation(preview))
    assert lost.value.code == 'AUTHORITY_UNREACHABLE'
    assert table['members']['b1']['state'] == 'tombstone'
    resumed = _service(runtime, home).remove(ORG, USER, device_ids=['b1'])
    assert resumed['phase'] == 'complete'
    assert resumed['operationId'] == preview['operationId']
    assert resumed['deviceIds'] == ['b1']
    assert len(runtime.membership_sidecar.backups) == 1
    assert table['members']['b2']['state'] == 'active'
    assert_member(runtime, home)


def test_revision_conflict_reconfirmation_never_removes_memberships(runtime, home):
    service, table = setup(runtime, home)
    preview = service.remove(ORG, USER, device_ids=['b1'])
    table['revision'] += 1
    with pytest.raises(OrgNetworkError) as refused:
        service.remove(ORG, USER, confirmed=True, **confirmation(preview))
    assert refused.value.code == 'REVISION_CONFLICT'
    refreshed = service.remove(ORG, USER, device_ids=['b1'])
    assert refreshed['phase'] == 'revision-confirmation'
    done = service.remove(ORG, USER, confirmed=True, **confirmation(refreshed))
    assert done['deviceIds'] == ['b1']
    assert done['upperLayerReceipt'] == 'preserved'
    assert_member(runtime, home)


@pytest.mark.parametrize('yes', [False, True])
def test_cli_selected_removal_requires_yes_and_keeps_memberships(runtime, home, monkeypatch, yes):
    from typer.testing import CliRunner
    from tests.shell.cli.org.test_cli_org import _cli_root_app, _cli_support
    service, table = setup(runtime, home)
    calls = []
    resolved = []

    def request(method, params, **_kwargs):
        if method == 'org.resolve':
            resolved.append(params)
            return {'ok': True, 'org': ORG, 'spaceId': service._require_space(ORG).space_id, 'notices': []}
        assert method == 'org.remove'
        calls.append(params)
        return service.remove(params['org'], params['user'], confirmed=params['confirmed'],
                              device_ids=params.get('deviceIds'), operation_id=params.get('operationId'))

    monkeypatch.setattr(_cli_support, '_daemon_request', request)
    args = ['org', 'remove', ORG, USER, '--device', 'b1', '--json']
    result = CliRunner().invoke(_cli_root_app, args + (['--yes'] if yes else []))
    payload = json.loads(result.stdout)
    assert resolved == [{'org': ORG}]
    if yes:
        assert result.exit_code == 0, result.output
        assert payload['deviceIds'] == ['b1']
        assert payload['membershipAction'] == 'preserved'
        assert calls[0] == {'org': ORG, 'user': USER, 'deviceIds': ['b1'], 'confirmed': False}
        assert calls[1]['deviceIds'] == ['b1']
        assert calls[1]['operationId'] == payload['operationId']
        assert table['members']['b1']['state'] == 'tombstone'
    else:
        assert result.exit_code == 1, result.output
        assert payload['code'] == 'CONFIRMATION_REQUIRED'
        assert calls == []
        assert table['members']['b1']['state'] == 'active'
    assert_member(runtime, home)


def test_help_explains_selected_and_default_removal():
    from typer.testing import CliRunner
    from tests.shell.cli.org.test_cli_org import _cli_root_app
    result = CliRunner().invoke(_cli_root_app, ['org', 'remove', '--help'], color=False,
                                env={'COLUMNS': '180', 'TERM': 'dumb'})
    assert result.exit_code == 0
    plain = ' '.join(result.stdout.split())
    for text in (
        '--device', 'repeatable', 'retain user memberships', '--yes',
        'Selecting the last active device also retains membership', 'Without this option',
    ):
        assert text in plain


@pytest.mark.parametrize('selected', [True, False])
def test_membership_action_trace_positive_and_negative_controls(runtime, home, monkeypatch, selected):
    service, _table = setup(runtime, home)
    writes = []
    original = service._remove_orgfs_member

    def recording_remove(org, space_id, user):
        writes.append((org, space_id, user))
        return original(org, space_id, user)

    monkeypatch.setattr(service, '_remove_orgfs_member', recording_remove)
    preview = service.remove(ORG, USER, **({'device_ids': ['b1']} if selected else {}))
    assert writes == []
    result = service.remove(ORG, USER, confirmed=True, **confirmation(preview))
    if selected:
        assert writes == []
        assert_member(runtime, home)
    else:
        assert writes == [(ORG, result['spaceId'], USER)]
        assert_member(runtime, home, False)
    print(json.dumps({'selected': selected, 'targets': result['deviceIds'],
                      'orgfsRemoveCalls': writes}))


def test_ipc_preview_and_confirmation_select_only_requested_devices(runtime, home):
    from mobe.core.domain.cells.kinds.org.network.ipc import ipc_org_remove
    from tests.daemon.org.network.test_org_lifecycle import _IpcApp
    _service0, table = setup(runtime, home)
    app = _IpcApp(runtime, home, owner=OWNER)
    preview = ipc_org_remove(app, {'org': ORG, 'user': USER, 'deviceIds': ['b1']})
    assert preview['deviceIds'] == ['b1']
    done = ipc_org_remove(app, {'org': ORG, 'user': USER, 'confirmed': True,
                                'operationId': preview['operationId'], 'deviceIds': preview['deviceIds']})
    assert done['phase'] == 'complete'
    assert table['members']['b1']['state'] == 'tombstone'
    assert table['members']['b2']['state'] == 'active'
    assert_member(runtime, home)


def test_orgfs_and_journal_reopen_preserve_user_memberships(runtime, home):
    from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
    service, _table = setup(runtime, home)
    preview = service.remove(ORG, USER, device_ids=['b1'])
    done = service.remove(ORG, USER, confirmed=True, **confirmation(preview))
    sidecar = runtime.membership_sidecar
    runtime.close()
    reopened = OrgFsRuntime(home / 'state', node_id='node-a', author='user:' + OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    reopened.membership_sidecar = sidecar
    try:
        assert_member(reopened, home)
        service = _service(reopened, home)
        with pytest.raises(OrgNetworkError) as refused:
            service.remove(ORG, USER, confirmed=True, **confirmation(done))
        assert refused.value.code == 'REMOVAL_CONFIRMATION_STALE'
        full = service.remove(ORG, USER)
        assert full['deviceIds'] == ['b2']
        service.remove(ORG, USER, confirmed=True, **confirmation(full))
        assert_member(reopened, home, False)
    finally:
        reopened.close()


@pytest.mark.parametrize(('has_leave_record', 'rejoined'), [(False, False), (True, False), (True, True)])
def test_leave_sweep_after_restart_requires_an_account_leave_record(runtime, home, has_leave_record, rejoined):
    from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
    from mobe.core.domain.cells.kinds.org.network.request import OrgAddressV2, VerifiedMailboxRequest
    from mobe.core.domain.cells.kinds.org.network.request.invitations import AccountInvitation, register_invitation, resolve_proof
    from mobe.core.domain.cells.kinds.org.network.request.store import mailbox_space_lock
    from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
    from tests.daemon.org.network.test_org_lifecycle import _as_bob, _bob_added_at
    from tests.support.tailnet_membership import key

    service, table = setup(runtime, home, ('b1',))
    sidecar = runtime.membership_sidecar
    scope = table['tailnetId']
    now = int(service._now().timestamp() * 1000)
    expiry = now + 60_000
    address = OrgAddressV2(scope, 'https://issuer.example.test', 'leave-case', sidecar.local['serverPublic'])
    invitation = AccountInvitation.create(address, expiry)
    peer = key('after-restart')
    proof = VerifiedMailboxRequest(
        'req-after-restart', address.mailbox_id, address.issuer, 'bob-sub', BOB, peer, now, expiry,
        invitation.nonce('bob-sub', BOB, peer),
    )
    with mailbox_space_lock(home, scope):
        register_invitation(home, invitation, tailnet_id=scope, now_ms=now)
    if has_leave_record:
        with _as_bob(runtime):
            OrgFsDirectoryStore(runtime.facade).put_leave_request(
                ORG, BOB, dict(org=ORG, user=BOB, requestedAt='t1', memberAddedAt=_bob_added_at(runtime, ORG)),
            )
    table['revision'] += 1
    table['members']['b1'].update(state='tombstone', revision=table['revision'], address='', clientPublicByServer={})
    assert resolve_proof(home, scope, scope, proof, now_ms=now, reserve=False) == expiry
    if rejoined:
        table['revision'] += 1
        table['members']['b-new'] = member(BOB, 'b-new') | {'revision': table['revision']}
    runtime.close()
    reopened = OrgFsRuntime(
        home / 'state', node_id='node-a', author='user:' + OWNER,
        actor_host_factory=lambda: ActorHostCustody(owner='orgfs', fallback=standalone_actor_host_registry),
    )
    reopened.membership_sidecar = sidecar
    try:
        result = _service(reopened, home).process_leave_requests(ORG)
        assert bool(result['processed']) is has_leave_record
        assert_member(reopened, home, not has_leave_record)
        expected = 'INVITE_WITHDRAWN' if has_leave_record else expiry
        assert resolve_proof(home, scope, scope, proof, now_ms=now, reserve=False) == expected
        assert all(row['state'] == 'tombstone' for row in table['members'].values() if row['owner'] == BOB)
    finally:
        reopened.close()


@pytest.mark.parametrize('device_only', [False, True])
def test_interruption_after_revoke_preserves_durable_seat_decision(runtime, home, monkeypatch, device_only):
    from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
    from mobe.core.edge.services.tailnet.lifecycle.departure import journal

    service, table = setup(runtime, home, ('b1',))
    sidecar = runtime.membership_sidecar
    preview = service.remove(ORG, USER, device_ids=['b1'] if device_only else None)
    save = journal.atomic_json_write

    class Interrupted(BaseException):
        pass

    def interrupt(path, data):
        if data.get('operationId') == preview['operationId'] and data['phase'] == 'complete':
            assert table['members']['b1']['state'] == 'tombstone'
            assert_member(runtime, home, device_only)
            raise Interrupted
        return save(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(journal, 'atomic_json_write', interrupt)
        with pytest.raises(Interrupted):
            service.remove(ORG, USER, confirmed=True, **confirmation(preview))

    saved = json.loads(next((home / 'tailnet/removals').glob('*.json')).read_text())
    assert saved['phase'] == 'tailnet-pending'
    assert saved['upperLayerReceipt'] == ('preserved' if device_only else 'committed')
    runtime.close()
    reopened = OrgFsRuntime(
        home / 'state', node_id='node-a', author='user:' + OWNER,
        actor_host_factory=lambda: ActorHostCustody(owner='orgfs', fallback=standalone_actor_host_registry),
    )
    reopened.membership_sidecar = sidecar
    try:
        assert_member(reopened, home, device_only)
        assert table['members']['b1']['state'] == 'tombstone'
    finally:
        reopened.close()


def test_seat_unreadable_after_prepare_stales_before_revoke_and_projection(
    runtime, home, monkeypatch
):
    from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError

    service, table = setup(runtime, home)
    space_id = table['tailnetId']
    projected: list[tuple[str, dict]] = []
    preview = service.remove(
        ORG,
        USER,
        device_ids=['b1'],
        project_devices=lambda sid, receipt: projected.append((sid, receipt)),
    )
    assert preview['phase'] == 'pending-confirmation'

    real_prepare = type(service._removal_log()).prepare_revoke
    real_space_meta = runtime.facade.space_meta
    fail_acl = False

    def space_meta_with_outage(sid: str):
        if fail_acl and sid == space_id:
            raise OrgFsError('unavailable', {'spaceId': sid})
        return real_space_meta(sid)

    def prepare_then_break_acl(*args, **kwargs):
        nonlocal fail_acl
        plan = real_prepare(*args, **kwargs)
        fail_acl = True
        return plan

    monkeypatch.setattr(runtime.facade, 'space_meta', space_meta_with_outage)
    monkeypatch.setattr(type(service._removal_log()), 'prepare_revoke', prepare_then_break_acl)
    with pytest.raises(OrgNetworkError) as refused:
        service.remove(
            ORG,
            USER,
            confirmed=True,
            project_devices=lambda sid, receipt: projected.append((sid, receipt)),
            **confirmation(preview),
        )
    assert refused.value.code == 'REMOVAL_CONFIRMATION_STALE'
    assert not any(op == 'member-revoke' for op, _ in runtime.membership_sidecar.calls)
    assert projected == []
    assert table['members']['b1']['state'] == 'active'
    assert_member(runtime, home)


def test_seat_unreadable_after_commit_blocks_projection_before_callback(
    runtime, home, monkeypatch
):
    from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError

    service, table = setup(runtime, home)
    space_id = table['tailnetId']
    projected: list[tuple[str, dict]] = []
    preview = service.remove(
        ORG,
        USER,
        device_ids=['b1'],
        project_devices=lambda sid, receipt: projected.append((sid, receipt)),
    )

    real_commit = type(service._removal_log()).commit_revoke
    real_space_meta = runtime.facade.space_meta
    fail_acl = False

    def space_meta_with_outage(sid: str):
        if fail_acl and sid == space_id:
            raise OrgFsError('unavailable', {'spaceId': sid})
        return real_space_meta(sid)

    def commit_then_break_acl(*args, **kwargs):
        nonlocal fail_acl
        receipt = real_commit(*args, **kwargs)
        fail_acl = True
        return receipt

    monkeypatch.setattr(runtime.facade, 'space_meta', space_meta_with_outage)
    monkeypatch.setattr(type(service._removal_log()), 'commit_revoke', commit_then_break_acl)
    with pytest.raises(OrgNetworkError) as refused:
        service.remove(
            ORG,
            USER,
            confirmed=True,
            project_devices=lambda sid, receipt: projected.append((sid, receipt)),
            **confirmation(preview),
        )
    assert refused.value.code == 'REMOVAL_CONFIRMATION_STALE'
    assert projected == []


def test_complete_root_removal_replay_fails_closed_when_acl_unreadable(
    runtime, home, monkeypatch
):
    from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError

    service, table = setup(runtime, home)
    space_id = table['tailnetId']
    acl_id = runtime.facade.space_meta(space_id)['aclSpaceId']
    preview = service.remove(ORG, USER)
    done = service.remove(ORG, USER, confirmed=True, **confirmation(preview))
    assert done['phase'] == 'complete'
    assert_member(runtime, home, False)
    revoke_count = sum(1 for op, _ in runtime.membership_sidecar.calls if op == 'member-revoke')
    assert revoke_count == 1

    real_space_meta = runtime.facade.space_meta
    real_require_allows = service._require_allows
    fail_meta = False

    def unreadable_meta(sid: str):
        if fail_meta and sid == space_id:
            raise OrgFsError('unavailable', {'spaceId': sid})
        return real_space_meta(sid)

    def allow_then_break_meta(**kwargs):
        nonlocal fail_meta
        real_require_allows(**kwargs)
        fail_meta = True

    with monkeypatch.context() as patch:
        patch.setattr(runtime.facade, 'space_meta', unreadable_meta)
        patch.setattr(service, '_require_allows', allow_then_break_meta)
        with pytest.raises(OrgNetworkError) as refused:
            service.remove(ORG, USER)
        assert refused.value.code == 'REMOVAL_CONFIRMATION_STALE'
    assert sum(1 for op, _ in runtime.membership_sidecar.calls if op == 'member-revoke') == revoke_count

    real_members = runtime.facade.members
    fail_members = False

    def unreadable_acl_members(sid: str):
        if fail_members and sid == acl_id:
            raise OrgFsError('unavailable', {'spaceId': sid})
        return real_members(sid)

    def allow_then_break_members(**kwargs):
        nonlocal fail_members
        real_require_allows(**kwargs)
        fail_members = True

    with monkeypatch.context() as patch:
        patch.setattr(runtime.facade, 'members', unreadable_acl_members)
        patch.setattr(service, '_require_allows', allow_then_break_members)
        with pytest.raises(OrgFsError) as refused_members:
            service.remove(ORG, USER)
        assert refused_members.value.code == 'unavailable'
    assert sum(1 for op, _ in runtime.membership_sidecar.calls if op == 'member-revoke') == revoke_count

    replayed = service.remove(ORG, USER)
    assert replayed['phase'] == 'complete'
    assert replayed['operationId'] == done['operationId']
