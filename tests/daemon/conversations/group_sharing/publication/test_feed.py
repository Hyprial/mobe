"""Read the same authenticated recap through each feed entry point on the guest daemon."""

from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.feed import recovery
from tests.daemon.conversations.group_messages.group_message_support import send
from tests.daemon.conversations.group_sharing.publication.test_exchange import (
    GUEST, _refused, _remove, card, change, golden_daemon as golden_daemon, pair as pair, shared as shared,
)


@pytest.fixture
def account(shared):
    app = shared.guest
    app._bound_inbox_uid = lambda: "guest"
    app.agents.list = lambda: []
    app._conversation_placement.read_fs().create_space("support", space_id=shared.route.view["spaceId"])
    app._conversation_placement.write_space(GUEST)
    return shared


def call(account, action, **params):
    return account.guest.dispatch_feed_request("feed.blocks." + action, {"from": GUEST, **params}, "ipc")


def target(account):
    return {"conversationId": account.cid, "blockId": account.block}


@pytest.mark.parametrize('during', ['allowed', 'for_reader'])
def test_continuous_replacement_cannot_expose_a_stale_detail_or_retry_forever(account, monkeypatch, during):
    change(account, True)
    publications = account.receiver.publications
    original = getattr(publications, during)
    reads = []

    def refresh(*args):
        reads.append(during)
        assert len(reads) <= 2
        account.source.sent.clear()
        account.source.sync()
        return original(*args)

    monkeypatch.setattr(publications, during, refresh)
    error = _refused(lambda: call(account, 'get', **target(account)))
    assert error.code == 'DAEMON_UNAVAILABLE'
    assert reads == [during, during]


@pytest.mark.parametrize('during', ['allowed', 'for_reader'])
@pytest.mark.parametrize('update', ['refresh', 'withdraw', 'remove'])
def test_a_new_snapshot_during_detail_reads_rechecks_the_current_admission(account, monkeypatch, during, update):
    change(account, True)
    assert card(account)['published']
    publications = account.receiver.publications
    original = getattr(publications, during)

    def replace_snapshot(*args):
        monkeypatch.setattr(publications, during, original)
        if update == 'remove':
            _remove(account)
        elif update == 'withdraw':
            change(account, False)
        else:
            account.source.sent.clear()
            account.source.sync()
        return original(*args)

    monkeypatch.setattr(publications, during, replace_snapshot)
    if update == 'refresh':
        assert call(account, 'get', **target(account))['item']['message'] == 'original'
        return
    error = _refused(lambda: call(account, 'get', **target(account)))
    if update == 'remove':
        assert error.code == 'CONVERSATION_NOT_MEMBER' and error.data['reason'] == 'removed'
    else:
        assert error.code == 'BLOCK_NOT_FOUND'


def test_group_reader_can_follow_a_post_and_only_mutate_personal_state(account):
    assert call(account, "list")["items"] == []
    change(account, True)
    assert card(account)["published"]
    item = call(account, "get", **target(account))["item"]
    assert item["remoteOnly"] and item["remoteSource"] == "group"
    assert not item["canReply"] and not item["canUnpublish"]
    assert item["org"] == "support" and item["message"] == "original" and item["tags"] == ["before"]
    for fields in ({}, {"org": "support"}, {"tag": "before"}, {"conversationId": account.cid}):
        page = call(account, "list", **fields)
        assert page["total"] == 1 and page["items"] == [item]
    assert call(account, "ref.resolve", ref=item["ref"]) == {**target(account), "org": "support"}
    assert call(account, "recover")["items"] == [item]
    assert call(account, "replies.list", **target(account))["replies"] == []
    assert _refused(lambda: call(account, "like.set", **target(account), liked=True)).code == "CALLER_NOT_AUTHORIZED"
    assert call(account, "save.set", **target(account), saved=True)["saved"]
    assert call(account, "read", items=[target(account)])["cleared"] == [target(account)]
    saved, = call(account, "list", list="saved")["items"]
    assert saved["saved"] and not saved["unread"]
    change(account, False)
    assert not call(account, "list")["items"]
    assert _refused(lambda: call(account, "get", **target(account))).code == "BLOCK_NOT_FOUND"
    assert _refused(lambda: call(account, "ref.resolve", ref=saved["ref"])).code == "BLOCK_NOT_FOUND"
    assert _refused(lambda: call(account, "save.set", **target(account), saved=True)).code == "BLOCK_NOT_FOUND"
    _remove(account)
    denied = _refused(lambda: call(account, "get", **target(account)))
    assert denied.code == "CONVERSATION_NOT_MEMBER" and denied.data["reason"] == "removed"


def test_a_paired_copy_cannot_undo_unpublish_or_removal(account):
    change(account, True)
    item = call(account, "get", **target(account))["item"]
    old = recovery._content(item)
    received = recovery._Read("prior", state="complete", rows=(old,))
    account.guest._owner_device_endpoint = SimpleNamespace(
        feed_reads=SimpleNamespace(request=lambda ticket: received), close=lambda: None,
    )
    assert call(account, "recover")["items"] == [item]
    pages = recovery.export_pages(account.guest, "paired", allowed=lambda *args: True)
    assert not any(page["items"] for page in pages)
    change(account, False)
    assert call(account, "recover")["items"] == []
    _remove(account)
    missing = call(account, "recover")
    assert missing["items"] == [] and missing["state"] == "partial"


def test_lost_confirmation_is_incomplete_and_invalidates_the_cursor(account):
    change(account, True)
    account.boot.advance()
    account.block = send(account.boot, account.cid, "another", kind="recap", key="more")["messageId"]
    change(account, True)
    page = call(account, "list", limit=1)
    assert page["total"] == 2 and page["nextCursor"]
    assert len(call(account, "list", cursor=page["nextCursor"])["items"]) == 1
    account.receiver._peer_online(SimpleNamespace(actor=account.route.peer["deviceId"], generation=2, sequence=1))
    pending = call(account, "list")
    assert pending["items"] == [] and pending["partial"]
    assert _refused(lambda: call(account, "get", **target(account))).code == "DAEMON_UNAVAILABLE"
    assert _refused(lambda: call(account, "list", cursor=page["nextCursor"])).code == "INVALID_ARGUMENT"
    account.receiver.sync()
    assert call(account, "list")["total"] == 2


@pytest.mark.parametrize("interruption", ["reconnect", "route", "directory"])
def test_restored_identical_content_does_not_revalidate_a_previous_recovery_cursor(account, interruption, monkeypatch):
    change(account, True)
    account.boot.advance()
    account.block = send(account.boot, account.cid, 'second', kind='recap', key='second')['messageId']
    change(account, True)
    first = call(account, 'recover', limit=1)
    args = {'cursor': first['nextCursor'], 'ticket': first['ticket']}
    assert len(call(account, 'recover', **args)['items']) == 1
    if interruption == 'reconnect':
        account.receiver._peer_online(SimpleNamespace(actor=account.route.peer['deviceId'], generation=2, sequence=1))
    elif interruption == 'route':
        with monkeypatch.context() as patch:
            patch.setattr(account.receiver.channel.direct, '_current', lambda route: False)
            assert _refused(lambda: card(account)).code == 'DAEMON_UNAVAILABLE'
    else:
        with monkeypatch.context() as patch:
            patch.setattr(account.guest._conversation_placement, 'org_spaces', lambda: {})
            assert not card(account)['published']
    account.receiver.sync()
    assert call(account, 'recover', limit=1)['items'] == first['items']
    assert _refused(lambda: call(account, 'recover', **args)).code == 'INVALID_ARGUMENT'


def test_paired_source_cannot_relabel_a_guest_post_as_local(account):
    change(account, True)
    item = call(account, 'get', **target(account))['item']
    stale = {**recovery._content(item), 'localGroup': True}
    received = recovery._Read('prior', state='complete', rows=(stale,))
    account.guest._owner_device_endpoint = SimpleNamespace(
        feed_reads=SimpleNamespace(request=lambda ticket: received), close=lambda: None,
    )
    change(account, False)
    result = call(account, 'recover')
    assert result['items'] == [] and result['state'] == 'partial'
    _remove(account)
    result = call(account, 'recover')
    assert result['items'] == [] and result['state'] == 'partial'


def test_pending_group_does_not_hide_a_paired_recovery_in_progress(account):
    change(account, True)
    account.receiver.publications.invalidate(account.cid)
    queue = []
    channel = SimpleNamespace(peers=lambda: (), stamp=lambda: "paired")
    reads = recovery.FeedReads(account.guest, channel, allowed=lambda *args: True, submit=queue.append)
    account.guest._owner_device_endpoint = SimpleNamespace(feed_reads=reads, close=reads.close)
    try:
        first = call(account, "recover")
        assert first["state"] == "syncing" and first["total"] is None
        queue.pop()()
        second = call(account, "recover", ticket=first["ticket"])
        assert second["state"] == "partial" and second["total"] is None
        account.receiver.sync()
        final = call(account, "recover", ticket=first["ticket"])
        assert final["state"] == "complete" and final["total"] == 1
        assert not queue
    finally:
        reads.close()
