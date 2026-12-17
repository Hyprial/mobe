"""Organization-bound membership over a golden daemon's real group root."""

from dataclasses import replace

import pytest

from mobe.core.app.application.messaging.direct_users.peer import Route
from mobe.core.app.application.messaging.inbox_surface.groups import requests
from tests.daemon.conversations.group_requests.group_request_support import OWNER, group_daemon, member_ids
from tests.support.golden.app import golden_daemon as golden_daemon

BOT = 'a.' + 'r' * 26
ADDRESS = 'agent:guest:node-b:' + BOT
ADD = 'conversations.members.add'


def _setup(golden, patch):
    boot = group_daemon(golden, patch)
    cid = boot.create(['alpha'], key='support')['conversationId']
    boot.advance()
    return boot, cid


def test_reused_add_key_cannot_report_success_for_another_member(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    boot.call(ADD, conversationId=cid, member='beta', idempotencyKey='same')
    error = boot.refused(ADD, conversationId=cid, member='gamma', idempotencyKey='same')
    assert error.code == 'INVALID_ARGUMENT'


def _routes(boot, patch):
    from mobe.core.app.application.messaging.inbox_surface.groups.remote import seats

    local = dict(uid='u.' + 'l' * 26, owner=boot.app.owner, deviceId=boot.app.node_id, addedAt='1')
    peer = dict(uid='u.' + 'g' * 26, owner='guest', deviceId='node-b', addedAt='2')
    space = next((row.space_id for row in boot.fs.spaces() if row.name == 'support'), None)
    if space is None:
        space = boot.fs.create_space('support').space_id
    route = Route('support', {'spaceId': space, 'tailnetId': 'net', 'authorityDeviceId': boot.app.node_id}, local, peer)
    routes = [route]
    targets = [dict(agentId=BOT, targetUri=ADDRESS, displayName='Pat', orgs=['support'], deliverable=True)]
    patch.setattr(seats, 'routes_for', lambda app: routes)
    patch.setattr(seats, 'chat_targets_for_app', lambda app: targets)
    return routes, targets


def test_same_org_user_agent_and_retries(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    _routes(boot, monkeypatch)
    for expected, reference in [('user:guest', 'user:guest'), (BOT, ADDRESS)]:
        args = dict(conversationId=cid, member='org/support/' + reference, idempotencyKey=expected)
        result = boot.call(ADD, **args)
        assert result['members'][-1]['memberId'] == expected
        assert result['members'][-1]['manager'] is False
        assert result == boot.call(ADD, **args)
        assert boot.call(ADD, **{**args, 'idempotencyKey': 'again-' + expected})['entryId'] is None
    group = boot.call('conversations.get', conversationId=cid)
    assert member_ids(group) == [OWNER, boot.agent_id('alpha'), 'user:guest', BOT]
    assert group['members'][-1]['address'] == ADDRESS
    assert 'seat' not in str(group)
    assert len(requests.group_log(boot.app).read(cid)) == 4


@pytest.mark.parametrize('reason', ['org', 'agent', 'device', 'owner', 'ambiguous', 'removed', 'local', 'naked'])
def test_unverified_reference_is_refused(golden_daemon, monkeypatch, reason):
    boot, cid = _setup(golden_daemon, monkeypatch)
    routes, targets = _routes(boot, monkeypatch)
    ref = 'org/support/' + ADDRESS
    if reason == 'org':
        targets[0]['orgs'] = ['other']
    elif reason == 'agent':
        targets[0]['agentId'] = 'a.' + 'q' * 26
    elif reason == 'device':
        routes[0].peer['deviceId'] = 'elsewhere'
    elif reason == 'owner':
        routes[0].peer['owner'] = 'unrelated'
    elif reason == 'ambiguous':
        routes.append(replace(routes[0], peer={**routes[0].peer, 'uid': 'u.' + 'e' * 26}))
    elif reason == 'removed':
        routes.clear()
    elif reason == 'local':
        routes[0].local['owner'] = 'unrelated'
    elif reason == 'naked':
        ref = ADDRESS
    rejected = boot.refused(ADD, conversationId=cid, member=ref, idempotencyKey='rejected')
    assert rejected.code == 'UNSUPPORTED_TARGET'
    assert member_ids(boot.call('conversations.get', conversationId=cid)) == [OWNER, boot.agent_id('alpha')]


def test_non_manager_cannot_invite_verified_peer(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    _routes(boot, monkeypatch)
    assert boot.refused(ADD, 'alpha', conversationId=cid, member='org/support/user:guest',
                        idempotencyKey='denied').code == 'CALLER_NOT_AUTHORIZED'

def test_group_scope_survives_a_removed_member(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    routes, _ = _routes(boot, monkeypatch)
    boot.call(ADD, conversationId=cid, member='org/support/user:guest', idempotencyKey='join')
    boot.call('conversations.members.remove', conversationId=cid, memberId='user:guest', idempotencyKey='leave')
    routes[0] = replace(routes[0], org='other')
    assert boot.refused(ADD, conversationId=cid, member='org/other/user:guest',
                        idempotencyKey='other').code == 'UNSUPPORTED_TARGET'


def test_only_authority_may_publish_a_root(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    routes, _ = _routes(boot, monkeypatch)
    routes[0].view["authorityDeviceId"] = "node-b"
    result = boot.refused(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="wrong-owner")
    assert result.code == "UNSUPPORTED_TARGET"


@pytest.mark.parametrize("reference", ["user:guest", ADDRESS])
@pytest.mark.parametrize("mismatch", ["space-owner", "creation-device"])
def test_other_owner_or_creation_device_keeps_root_private(golden_daemon, monkeypatch, mismatch, reference):
    with monkeypatch.context() as patch:
        if mismatch == "creation-device":
            patch.setattr(requests, "_writer", lambda app: "other-node")
        boot, cid = _setup(golden_daemon, monkeypatch)
    routes, _ = _routes(boot, monkeypatch)
    if mismatch == "space-owner":
        _change_space_owner(boot, monkeypatch, routes[0])
    log = requests.group_log(boot.app)
    before = log.read(cid)
    result = boot.refused(ADD, conversationId=cid, member="org/support/" + reference, idempotencyKey="deny")
    assert result.code == "UNSUPPORTED_TARGET"
    assert log.read(cid) == before
    assert member_ids(boot.call('conversations.get', conversationId=cid)) == [OWNER, boot.agent_id('alpha')]


def _change_space_owner(boot, patch, route):
    spaces = boot.fs.spaces
    patch.setattr(boot.fs, 'spaces', lambda: [
        replace(space, owner='user:other') if space.space_id == route.view['spaceId'] else space
        for space in spaces()
    ])


def test_other_device_cannot_write_shared_owner_log(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    _routes(boot, monkeypatch)
    boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="share")
    log = requests.group_log(boot.app)
    before = log.read(cid)
    monkeypatch.setattr(requests, "_writer", lambda app: "other-node")
    result = boot.refused(ADD, conversationId=cid, member="beta", idempotencyKey="second-device")
    assert result.code == "DAEMON_UNAVAILABLE"
    assert log.read(cid) == before


@pytest.mark.parametrize("reference", ["user:guest", "user:u." + "p" * 26, ADDRESS])
def test_bare_remote_member_explains_scoped_add_without_guessing_an_organization(
    golden_daemon, monkeypatch, reference
):
    boot, cid = _setup(golden_daemon, monkeypatch)
    _routes(boot, monkeypatch)
    log = requests.group_log(boot.app)
    before = log.read(cid)
    result = boot.refused(ADD, conversationId=cid, member=reference, idempotencyKey="unscoped")
    assert result.code == "UNSUPPORTED_TARGET"
    assert result.data == {"member": reference}
    assert "org/<encoded-org>/" in str(result)
    assert "user:<account>" in str(result)
    assert "user:u." in str(result)
    assert log.read(cid) == before


def test_invalid_scoped_member_explains_verification_without_disclosing_roster(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    _routes(boot, monkeypatch)
    log = requests.group_log(boot.app)
    before = log.read(cid)
    result = boot.refused(ADD, conversationId=cid, member="org/support/user:u." + "p" * 26,
                          idempotencyKey="wrong-ref")
    assert result.code == "UNSUPPORTED_TARGET"
    assert "user:<account>" in str(result)
    assert "authority device" in str(result)
    assert "guest" not in str(result)
    assert log.read(cid) == before
