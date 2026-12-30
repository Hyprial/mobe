"""Organization-bound membership over a golden daemon's real group root."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from threading import Barrier, local

import pytest

from mobe.core.app.application.messaging.direct_users.peer import Route
from mobe.core.app.application.messaging.inbox_surface.groups import requests
from mobe.core.runtime.ports import StorageError
from mobe.kernel import DaemonRequestError
from tests.daemon.conversations.conversation_support import home_space
from tests.daemon.conversations.group_requests.group_request_support import OWNER, group_daemon, member_ids
from tests.support.golden.app import golden_daemon as golden_daemon

BOT = 'a.' + 'r' * 26
ADDRESS = 'agent:guest:node-b:' + BOT
ADD = 'conversations.members.add'
REMOVE = 'conversations.members.remove'
GUEST = 'org/support/user:guest'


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
    patch.setattr(seats, 'routes_for', lambda app, **_: routes)
    patch.setattr(seats, 'local_rosters', lambda app: [(route.org, route.view, route.local, [route.local])])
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


def _race_after_read(boot, patch, method, cid, pair, *, allow_conflict=False):
    original = requests._existing_read
    both_read = Barrier(2, timeout=10)
    seen = local()

    def together(log, group, **kwargs):
        result = original(log, group, **kwargs)
        if group == cid and not getattr(seen, "ready", False):
            seen.ready = True
            both_read.wait()
        return result

    def submit(args):
        try:
            return boot.call(method, conversationId=cid, **args)
        except DaemonRequestError as error:
            if allow_conflict and error.code == "INVALID_ARGUMENT":
                return None
            raise

    with patch.context() as race, ThreadPoolExecutor(max_workers=2) as workers:
        race.setattr(requests, "_existing_read", together)
        jobs = [workers.submit(submit, args) for args in pair]
        return [job.result(timeout=15) for job in jobs]


@pytest.mark.parametrize("second_key", ["first", "other"])
def test_concurrent_adds_change_the_root_once(golden_daemon, monkeypatch, second_key):
    boot, cid = _setup(golden_daemon, monkeypatch)
    _routes(boot, monkeypatch)
    changes = []
    monkeypatch.setattr(requests, "notify_history", lambda app, group, backfill, members: changes.append(group))
    pair = [dict(member=GUEST, idempotencyKey=key) for key in ("first", second_key)]
    answers = _race_after_read(boot, monkeypatch, ADD, cid, pair)
    expected = [OWNER, boot.agent_id("alpha"), "user:guest"]
    assert [member_ids(answer) for answer in answers] == [expected, expected]
    rows = [row for row in requests.group_log(boot.app).read(cid)
            if row.system and row.system.member_id == "user:guest"]
    assert len(rows) == 1
    assert changes == [cid]
    assert {answer["entryId"] for answer in answers} == (
        {rows[0].entry_id} if second_key == "first" else {None, rows[0].entry_id}
    )
    boot.call(REMOVE, conversationId=cid, memberId="user:guest", idempotencyKey="remove")
    for args, answer in zip(pair, answers, strict=True):
        replay = boot.call(ADD, conversationId=cid, **args)
        assert replay["entryId"] == answer["entryId"]
        assert member_ids(replay) == expected[:-1]
    assert changes == [cid, cid]


def test_no_change_add_binds_key_and_never_restores_a_removed_member(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    _routes(boot, monkeypatch)
    boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="first")
    again = dict(conversationId=cid, member=GUEST, idempotencyKey="no-change")
    assert boot.call(ADD, **again)["entryId"] is None
    before = requests.group_log(boot.app).read(cid)
    assert boot.refused(ADD, **{**again, "member": "beta"}).code == "INVALID_ARGUMENT"
    assert requests.group_log(boot.app).read(cid) == before
    removed = boot.call(REMOVE, conversationId=cid, memberId="user:guest", idempotencyKey="gone")
    replay = boot.call(ADD, **again)
    assert replay == {**removed, "entryId": None}
    assert len(requests.group_log(boot.app).read(cid)) == len(before) + 1


def test_delayed_add_cannot_restore_a_member_who_joined_and_left(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    _routes(boot, monkeypatch)
    original = requests._existing_read

    def interleave(*args, **kwargs):
        result = original(*args, **kwargs)
        monkeypatch.setattr(requests, "_existing_read", original)
        boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="inside")
        boot.call(REMOVE, conversationId=cid, memberId="user:guest", idempotencyKey="undo")
        return result

    monkeypatch.setattr(requests, "_existing_read", interleave)
    for _ in range(2):
        error = boot.refused(ADD, conversationId=cid, member=GUEST, idempotencyKey="delayed")
        assert error.code == "INVALID_ARGUMENT"
    assert "user:guest" not in member_ids(boot.call("conversations.get", conversationId=cid))
    assert len(requests.group_log(boot.app).read(cid)) == 4


@pytest.mark.parametrize("key", ["local", "again", "new-local"])
def test_shared_root_rechecks_owner_before_a_local_add_or_replay(golden_daemon, monkeypatch, key):
    boot, cid = _setup(golden_daemon, monkeypatch)
    routes, _ = _routes(boot, monkeypatch)
    boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="share")
    for op in ("local", "again"):
        boot.call(ADD, conversationId=cid, member="beta", idempotencyKey=op)
    before = requests.group_log(boot.app).read(cid)
    _change_space_owner(boot, monkeypatch, routes[0])
    member = "gamma" if key == "new-local" else "beta"
    error = boot.refused(ADD, conversationId=cid, member=member, idempotencyKey=key)
    assert error.code == "CALLER_NOT_AUTHORIZED"
    assert requests.group_log(boot.app).read(cid) == before


def test_stale_document_rechecks_the_original_seat_before_retry(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    routes, _ = _routes(boot, monkeypatch)
    original = boot.fs.write_text
    writes = []

    def replace_seat(*args, **kwargs):
        writes.append(1)
        if len(writes) == 1:
            routes[0].peer["addedAt"] = "48"
            raise StorageError("stale-write")
        return original(*args, **kwargs)

    monkeypatch.setattr(boot.fs, "stored_writes_available", lambda: False, raising=False)
    monkeypatch.setattr(boot.fs, "write_text", replace_seat)
    error = boot.refused(ADD, conversationId=cid, member=GUEST, idempotencyKey="stale")
    assert error.code == "UNSUPPORTED_TARGET"
    assert writes == [1]
    assert len(requests.group_log(boot.app).read(cid)) == 2


def test_unchanged_add_survives_the_arrival_of_a_lower_home(golden_daemon, monkeypatch):
    from mobe.core.app.composition.conversations.placement import OwnerHomeGroupPlacement

    boot, cid = _setup(golden_daemon, monkeypatch)
    operation = dict(conversationId=cid, member="alpha", idempotencyKey="no-change")
    assert boot.call(ADD, **operation)["entryId"] is None
    original = OwnerHomeGroupPlacement.read_spaces
    other = boot.fs.create_space("other-home").space_id
    monkeypatch.setattr(OwnerHomeGroupPlacement, "read_spaces", lambda self, fs: (other, *original(self, fs)))
    monkeypatch.setattr(OwnerHomeGroupPlacement, "write_space", lambda self: other)
    boot.call(REMOVE, conversationId=cid, memberId=boot.agent_id("alpha"), idempotencyKey="release")
    answer = boot.call(ADD, **operation)
    assert answer["entryId"] is None
    assert member_ids(answer) == [OWNER]


def _root_blocks(boot, cid):
    return boot.fs.read_text(home_space(boot.fs), f"conversations/{cid}.blocks")


def test_no_change_receipts_are_private_bounded_and_stable(golden_daemon, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups.remote import exchange

    boot, cid = _setup(golden_daemon, monkeypatch)
    routes, _ = _routes(boot, monkeypatch)
    boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="share")
    before = _root_blocks(boot, cid)[0]
    log = requests.group_log(boot.app)
    projected = exchange._project(log.read_status(cid), routes[0])
    assert projected and len(projected) == 3
    keys = [f"private-retry-key-{i}" for i in range(8)]
    for key in keys:
        assert boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey=key)["entryId"] is None
    after, version = _root_blocks(boot, cid)
    added = json.loads(after).items() - json.loads(before).items()
    assert len(added) == len(keys)
    assert len(after.encode()) - len(before.encode()) < 192 * len(keys)
    assert all("private-retry" not in key + value and "guest" not in key + value for key, value in added)
    assert all(json.loads(value)["outcome"] == "unchanged" for _, value in added)
    assert exchange._project(log.read_status(cid), routes[0]) == projected
    for key in reversed(keys):
        assert boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey=key)["entryId"] is None
    assert _root_blocks(boot, cid) == (after, version)


def _fail_write(boot, patch, *, after_save):
    original = boot.fs.write_text
    attempts = []

    def interrupt(*args, **kwargs):
        attempts.append(1)
        if after_save:
            original(*args, **kwargs)
            raise StorageError("SUBMIT_OUTCOME_UNKNOWN", {"commitState": "unknown"})
        raise StorageError("unavailable")

    patch.setattr(boot.fs, "stored_writes_available", lambda: False, raising=False)
    patch.setattr(boot.fs, "write_text", interrupt)
    return attempts


@pytest.mark.parametrize("already_added", [False, True])
@pytest.mark.parametrize("saved", [False, True])
def test_add_failure_is_not_retried_and_never_revives_a_confirmed_result(
    golden_daemon, monkeypatch, already_added, saved,
):
    boot, cid = _setup(golden_daemon, monkeypatch)
    _routes(boot, monkeypatch)
    if already_added:
        boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="first")
    before = _root_blocks(boot, cid)
    args = dict(conversationId=cid, member=GUEST, idempotencyKey="interrupted")
    with monkeypatch.context() as patch:
        writes = _fail_write(boot, patch, after_save=saved)
        error = boot.refused(ADD, **args)
    assert writes == [1]
    assert error.code == ("SUBMIT_OUTCOME_UNKNOWN" if saved else "DAEMON_UNAVAILABLE")
    observed = boot.call("conversations.get", conversationId=cid)
    assert ("user:guest" in member_ids(observed)) == (already_added or saved)
    if saved:
        assert error.data == {"commitState": "unknown"}
        boot.call(REMOVE, conversationId=cid, memberId="user:guest", idempotencyKey="undo")
    else:
        assert _root_blocks(boot, cid) == before
    replay = boot.call(ADD, **args)
    assert ("user:guest" in member_ids(replay)) == (not saved)
    assert (replay["entryId"] is None) == already_added
    rows = requests.group_log(boot.app).read(cid)
    assert sum(row.system.event == "member-added" and row.system.member_id == "user:guest" for row in rows) == 1


def test_distinct_agents_with_the_same_label_and_one_user_on_two_devices(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    routes, targets = _routes(boot, monkeypatch)
    routes.append(replace(routes[0], peer={**routes[0].peer, "deviceId": "node-c"}))
    other = "a." + "d" * 26
    targets.append({**targets[0], "targetUri": "agent:guest:node-c:" + other, "agentId": other})
    chosen = boot.call(ADD, conversationId=cid, member="org/support/" + ADDRESS, idempotencyKey="selected")
    assert member_ids(chosen) == [OWNER, boot.agent_id("alpha"), BOT]
    assert chosen["members"][-1]["displayName"] == targets[1]["displayName"]
    user = boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="account")
    routes.reverse()
    assert boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="account") == user
    assert boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="again")["entryId"] is None
    assert member_ids(user) == [OWNER, boot.agent_id("alpha"), BOT, "user:guest"]


def test_one_concurrent_key_cannot_confirm_two_targets(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    pair = [dict(member=name, idempotencyKey="one") for name in ("beta", "gamma")]
    answers = _race_after_read(boot, monkeypatch, ADD, cid, pair, allow_conflict=True)
    assert answers.count(None) == 1
    winner = 1 - answers.index(None)
    assert member_ids(answers[winner]) == [OWNER, boot.agent_id("alpha"), boot.agent_id(pair[winner]["member"])]
    rows = requests.group_log(boot.app).read(cid)
    assert len(rows) == 3 and rows[-1].entry_id == answers[winner]["entryId"]


def test_other_concurrent_members_use_strictly_increasing_join_times(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    monkeypatch.setattr(requests, "_stamp", lambda rows: rows[-1].created_at_ms + 1)
    pair = [dict(member=name, idempotencyKey=name) for name in ("beta", "gamma")]
    answers = _race_after_read(boot, monkeypatch, ADD, cid, pair)
    rows = requests.group_log(boot.app).read(cid)
    assert len(rows) == 4
    assert {row.entry_id for row in rows[-2:]} == {answer["entryId"] for answer in answers}
    assert rows[-2].created_at_ms < rows[-1].created_at_ms
    assert all(row.created_at_ms == row.recorded_at_ms == row.system.member.joined_at_ms for row in rows)


@pytest.mark.parametrize("second_key", ["remove", "other"])
def test_concurrent_removals_cannot_remove_a_new_join(golden_daemon, monkeypatch, second_key):
    boot, cid = _setup(golden_daemon, monkeypatch)
    _routes(boot, monkeypatch)
    first = boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="first")
    changes = []
    monkeypatch.setattr(requests, "notify_history", lambda app, group, backfill, members: changes.append(group))
    pair = [dict(memberId="user:guest", idempotencyKey=key) for key in ("remove", second_key)]
    answers = _race_after_read(boot, monkeypatch, REMOVE, cid, pair)
    remaining = [OWNER, boot.agent_id("alpha")]
    assert [member_ids(answer) for answer in answers] == [remaining, remaining]
    rows = [row for row in requests.group_log(boot.app).read(cid)
            if row.system and row.system.event == "member-removed"]
    assert len(rows) == 1
    assert changes == [cid]
    assert {answer["entryId"] for answer in answers} == (
        {rows[0].entry_id} if second_key == "remove" else {None, rows[0].entry_id}
    )
    latest = boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="again")
    assert latest["entryId"] != first["entryId"]
    before = _root_blocks(boot, cid)
    for args, answer in zip(pair, answers, strict=True):
        replay = boot.call(REMOVE, conversationId=cid, **args)
        assert replay == {**latest, "entryId": answer["entryId"]}
    assert changes == [cid, cid]
    assert _root_blocks(boot, cid) == before


@pytest.mark.parametrize("initially_present", [True, False])
def test_remove_key_cannot_switch_target_or_remove_a_new_join(golden_daemon, monkeypatch, initially_present):
    boot, cid = _setup(golden_daemon, monkeypatch)
    _routes(boot, monkeypatch)
    if initially_present:
        boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="add")
    args = dict(conversationId=cid, memberId="user:guest", idempotencyKey="remove")
    initial = boot.call(REMOVE, **args)
    assert bool(initial["entryId"]) is initially_present
    latest = boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="new")
    before = _root_blocks(boot, cid)
    assert boot.refused(REMOVE, **{**args, "memberId": boot.agent_id("alpha")}).code == "INVALID_ARGUMENT"
    assert boot.call(REMOVE, **args) == {**latest, "entryId": initial["entryId"]}
    assert _root_blocks(boot, cid) == before


@pytest.mark.parametrize("initially_present", [True, False])
def test_delayed_remove_after_a_new_join_stays_invalid(golden_daemon, monkeypatch, initially_present):
    from types import SimpleNamespace

    boot, cid = _setup(golden_daemon, monkeypatch)
    _routes(boot, monkeypatch)
    if initially_present:
        boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="first")
    original = requests._existing_read
    changes = []

    def interleave(*args, **kwargs):
        result = original(*args, **kwargs)
        patch.setattr(requests, "_existing_read", original)
        if initially_present:
            boot.call(REMOVE, conversationId=cid, memberId="user:guest", idempotencyKey="earlier")
        boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="new")
        changes.clear()
        return result

    exchange = SimpleNamespace(current=lambda: {}, changed=SimpleNamespace(set=lambda: changes.append("share")))
    with monkeypatch.context() as patch:
        patch.setattr(boot.app, "_direct_messages", SimpleNamespace(groups=exchange), raising=False)
        patch.setattr(requests, "notify_history", lambda *a: changes.append("history"))
        patch.setattr(requests, "_existing_read", interleave)
        for _ in range(2):
            error = boot.refused(REMOVE, conversationId=cid, memberId="user:guest", idempotencyKey="pending")
            assert error.code == "INVALID_ARGUMENT"
    assert changes == []
    assert member_ids(boot.call("conversations.get", conversationId=cid)) == [OWNER, boot.agent_id("alpha"), "user:guest"]
    assert len(requests.group_log(boot.app).read(cid)) == (5 if initially_present else 3)


@pytest.mark.parametrize("lost", ["space-owner", "authority-device"])
def test_group_read_rechecks_management_after_shared_authority_loss(golden_daemon, monkeypatch, lost):
    boot, cid = _setup(golden_daemon, monkeypatch)
    private = boot.create(["beta"], title="private", key="private")["conversationId"]
    routes, _ = _routes(boot, monkeypatch)
    boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="share")
    opened = boot.call("conversations.get", conversationId=cid)
    assert opened["canManageMembers"] is True
    assert member_ids(opened) == [OWNER, boot.agent_id("alpha"), "user:guest"]

    if lost == "space-owner":
        _change_space_owner(boot, monkeypatch, routes[0])
    else:
        routes[0].view["authorityDeviceId"] = "node-b"
    error = boot.refused(REMOVE, conversationId=cid, memberId="user:guest", idempotencyKey="stale")
    assert error.code == "CALLER_NOT_AUTHORIZED"
    local = boot.call("conversations.get", conversationId=private)
    assert local["canManageMembers"] is True
    assert member_ids(local) == [OWNER, boot.agent_id("beta")]
    refreshed = boot.call("conversations.get", conversationId=cid)
    assert refreshed["members"] == opened["members"]
    assert refreshed["canManageMembers"] is False


def test_shared_root_still_requires_a_verified_seat_after_the_last_guest_leaves(golden_daemon, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups.remote import seats

    boot, cid = _setup(golden_daemon, monkeypatch)
    _routes(boot, monkeypatch)
    boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="share")
    boot.call(REMOVE, conversationId=cid, memberId="user:guest", idempotencyKey="remove")
    before = boot.call("conversations.get", conversationId=cid)
    assert before["canManageMembers"] is True
    monkeypatch.setattr(seats, "local_rosters", lambda app: ())
    error = boot.refused(ADD, conversationId=cid, member="beta", idempotencyKey="local")
    assert error.code == "CALLER_NOT_AUTHORIZED"
    assert boot.call("conversations.get", conversationId=cid) == {**before, "canManageMembers": False}


@pytest.mark.parametrize("key", ["remove", "unchanged", "new"])
def test_shared_remove_rechecks_authority_including_replays(golden_daemon, monkeypatch, key):
    boot, cid = _setup(golden_daemon, monkeypatch)
    routes, _ = _routes(boot, monkeypatch)
    boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="first")
    for prior in ("remove", "unchanged"):
        boot.call(REMOVE, conversationId=cid, memberId="user:guest", idempotencyKey=prior)
    boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="new")
    before = _root_blocks(boot, cid)
    _change_space_owner(boot, monkeypatch, routes[0])
    error = boot.refused(REMOVE, conversationId=cid, memberId="user:guest", idempotencyKey=key)
    assert error.code == "CALLER_NOT_AUTHORIZED"
    assert _root_blocks(boot, cid) == before


def test_leave_replay_is_limited_to_the_agent_that_left(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    args = dict(conversationId=cid, memberId=boot.agent_id("alpha"), idempotencyKey="leave")
    first = boot.call(REMOVE, "alpha", **args)
    before = _root_blocks(boot, cid)
    assert boot.call(REMOVE, "alpha", **args) == first
    assert boot.refused(REMOVE, "alpha", **{**args, "memberId": OWNER}).code == "CONVERSATION_NOT_MEMBER"
    assert _root_blocks(boot, cid) == before


@pytest.mark.parametrize("present", [True, False])
@pytest.mark.parametrize("saved", [True, False])
def test_interrupted_remove_replayed_only_after_reading_the_result(golden_daemon, monkeypatch, present, saved):
    boot, cid = _setup(golden_daemon, monkeypatch)
    _routes(boot, monkeypatch)
    if present:
        boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="first")
    before = _root_blocks(boot, cid)
    args = dict(conversationId=cid, memberId="user:guest", idempotencyKey="remove")
    with monkeypatch.context() as patch:
        writes = _fail_write(boot, patch, after_save=saved)
        error = boot.refused(REMOVE, **args)
    assert writes == [1]
    assert error.code == ("SUBMIT_OUTCOME_UNKNOWN" if saved else "DAEMON_UNAVAILABLE")
    observed = boot.call("conversations.get", conversationId=cid)
    assert ("user:guest" in member_ids(observed)) == (present and not saved)
    if not saved:
        assert _root_blocks(boot, cid) == before
        assert bool(boot.call(REMOVE, **args)["entryId"]) is present
    else:
        assert error.data == {"commitState": "unknown"}
    current = boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="rejoin")
    before_retry = _root_blocks(boot, cid)
    replay = boot.call(REMOVE, **args)
    assert member_ids(replay) == member_ids(current)
    assert bool(replay["entryId"]) is present
    assert _root_blocks(boot, cid) == before_retry


def test_only_real_membership_changes_notify_the_exchange(golden_daemon, monkeypatch):
    from types import SimpleNamespace

    boot, cid = _setup(golden_daemon, monkeypatch)
    _routes(boot, monkeypatch)
    notices = []
    exchange = SimpleNamespace(current=lambda: {}, changed=SimpleNamespace(set=lambda: notices.append("share")))
    monkeypatch.setattr(requests, "notify_history", lambda *args: notices.append("history"))
    with monkeypatch.context() as patch:
        patch.setattr(boot.app, "_direct_messages", SimpleNamespace(groups=exchange), raising=False)
        for method, params in ((ADD, {"member": GUEST}), (REMOVE, {"memberId": "user:guest"})):
            for key in ("real", "repeated"):
                change = dict(conversationId=cid, idempotencyKey=key, **params)
                first = boot.call(method, **change)
                assert bool(first["entryId"]) is (key == "real")
                assert boot.call(method, **change) == first
            assert notices == ["history", "share"]
            notices.clear()


@pytest.mark.parametrize("method", [ADD, REMOVE])
@pytest.mark.parametrize("outcome", ["save", "authority-lost", "stale-again"])
def test_member_write_rechecks_once_after_version_conflict(golden_daemon, monkeypatch, method, outcome):
    boot, cid = _setup(golden_daemon, monkeypatch)
    routes, _ = _routes(boot, monkeypatch)
    boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="shared")
    target = {"member": "beta"} if method == ADD else {"memberId": "user:guest"}
    before = _root_blocks(boot, cid)
    original = boot.fs.write_text
    attempts = []

    def conflict(*args, **kwargs):
        attempts.append(1)
        if outcome == "authority-lost":
            routes[0].view["authorityDeviceId"] = "another-device"
        if len(attempts) == 1 or outcome == "stale-again":
            raise StorageError("stale-write")
        return original(*args, **kwargs)

    monkeypatch.setattr(boot.fs, "stored_writes_available", lambda: False, raising=False)
    monkeypatch.setattr(boot.fs, "write_text", conflict)
    params = dict(conversationId=cid, idempotencyKey="change", **target)
    if outcome == "save":
        answer = boot.call(method, **params)
        assert boot.call(method, **params) == answer
        assert len(attempts) == 2
        rows = requests.group_log(boot.app).read(cid)
        assert len(rows) == 4 and rows[-1].entry_id == answer["entryId"]
    else:
        refused = boot.refused(method, **params)
        lost = outcome == "authority-lost"
        assert refused.code == ("CALLER_NOT_AUTHORIZED" if lost else "DAEMON_UNAVAILABLE")
        assert len(attempts) == (1 if lost else 2)
        assert _root_blocks(boot, cid) == before


def test_guest_need_not_remain_in_the_organization_for_removal(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    routes, _ = _routes(boot, monkeypatch)
    boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="join")
    routes.clear()
    answer = boot.call(REMOVE, conversationId=cid, memberId="user:guest", idempotencyKey="gone")
    assert answer["entryId"]
    assert member_ids(answer) == [OWNER, boot.agent_id("alpha")]


def test_conflicting_private_receipts_in_two_homes_refuse_replay(golden_daemon, monkeypatch):
    from mobe.core.app.composition.conversations.placement import OwnerHomeGroupPlacement

    boot, cid = _setup(golden_daemon, monkeypatch)
    args = dict(conversationId=cid, memberId=boot.agent_id("beta"), idempotencyKey="absent")
    assert boot.call(REMOVE, **args)["entryId"] is None
    before = _root_blocks(boot, cid)
    data = json.loads(before[0])
    key = next(k for k in data if k.startswith("member-op:"))
    other = boot.fs.create_space("other-home").space_id
    original = OwnerHomeGroupPlacement.read_spaces
    boot.fs.mkdir(other, "conversations")
    altered = data[key].replace("unchanged", "superseded")
    assert altered != data[key]
    boot.fs.write_text(other, f"conversations/{cid}.blocks", json.dumps({key: altered}))
    monkeypatch.setattr(OwnerHomeGroupPlacement, "read_spaces", lambda self, fs: (other, *original(self, fs)))
    assert boot.refused(REMOVE, **args).code == "DAEMON_UNAVAILABLE"
    assert _root_blocks(boot, cid) == before
