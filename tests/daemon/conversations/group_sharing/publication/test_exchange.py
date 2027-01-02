"""Exercise publication-only changes over the two account group channel."""

from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.inbox_surface.groups import requests
from mobe.core.app.application.messaging.inbox_surface.groups.remote import seats
from tests.daemon.conversations.blocks.test_publish_policy import _publish
from tests.daemon.conversations.group_messages.group_message_support import OWNER, handle, send
from tests.daemon.conversations.group_sharing.removed_reason.test_removed_reason import (
    BOT, GUEST, _history, _join, _refused, _rejoin, _remove, golden_daemon as golden_daemon, pair as pair,
)
from tests.daemon.conversations.group_sharing.self_leave.test_progress import _args, _call, _caller, _status
from tests.daemon.conversations.group_sharing.test_remote_members import ADD, ADDRESS


@pytest.fixture
def shared(pair, monkeypatch):
    route = pair.route
    directory = SimpleNamespace(space_id=route.view["spaceId"])
    for app in (pair.boot.app, pair.guest):
        monkeypatch.setattr(app._conversation_placement, "org_spaces", lambda: {route.org: directory})

    def rosters(app):
        local = route.local if app is pair.guest else route.peer
        return [(route.org, route.view, local, [route.local, route.peer])]

    monkeypatch.setattr(seats, "local_rosters", rosters)
    _caller(pair)
    _join(pair)
    pair.boot.advance()
    pair.block = send(pair.boot, pair.cid, "original", key="recap", kind="recap", tags=["before"])["messageId"]
    pair.source.sync()
    pair.receiver.sync()
    return pair


def change(shared, published):
    shared.boot.advance()
    assert _publish(shared.boot, OWNER, shared.cid, shared.block, published)["published"] is published
    shared.source.sync()
    shared.receiver.sync()


def card(shared):
    row, = (entry for entry in _history(shared)["entries"] if entry["messageId"] == shared.block)
    return row


def eligible(shared):
    return requests.published_group(
        shared.guest, {"conversationId": shared.cid}, trusted_origin="ipc", document_org=None,
    )[1:]


def test_publication_alone_refreshes_an_account_without_owned_groups(shared):
    assert not shared.receiver.local().groups()
    assert not card(shared)["published"]
    previous = len(shared.bus.frames)
    change(shared, True)
    assert len(shared.bus.frames) > previous
    assert card(shared)["published"] is True
    assert eligible(shared) == ("support", {shared.block})
    change(shared, False)
    assert not card(shared)["published"]
    assert card(shared)["message"] == "original"
    change(shared, True)
    assert card(shared)["published"] is True


def test_edit_after_withdrawal_replaces_the_text_and_ordered_tags_together(shared):
    change(shared, True)
    change(shared, False)
    shared.boot.advance()
    handle(shared.boot, "conversations.block.edit", conversationId=shared.cid, blockId=shared.block,
           message="edited", tags=["second", "first"])
    shared.source.sync()
    shared.receiver.sync()
    row = card(shared)
    assert row["message"] == "edited"
    assert row["tags"] == ["second", "first"]
    assert not row["published"]
    assert row["editedAtMs"] > 0
    change(shared, True)
    assert card(shared)["tags"] == ["second", "first"]
    assert card(shared)["published"]


def test_reader_on_the_same_device_cannot_inherit_earlier_publications(shared):
    shared.boot.advance()
    shared.boot.call(ADD, conversationId=shared.cid, member="org/support/" + ADDRESS, idempotencyKey="agent")
    change(shared, True)
    shared.guest.agents.get = lambda key: SimpleNamespace(uri=ADDRESS, agent_id=BOT) if key == BOT else None
    guest = requests.read_for_member(shared.guest, shared.cid, GUEST)
    agent = requests.read_for_member(shared.guest, shared.cid, BOT)
    assert guest.overlays.publishes[shared.block].published
    assert shared.block not in agent.overlays.publishes
    assert shared.block not in {entry.entry_id for entry in agent.entries}
    _remove(shared)
    assert _refused(lambda: eligible(shared)).data["reason"] == "removed"
    _rejoin(shared)
    shared.receiver.sync()
    assert shared.block not in {entry["messageId"] for entry in _history(shared)["entries"]}
    assert shared.block not in eligible(shared)[1]


def test_legacy_history_contains_no_admission_or_private_operation_keys(shared):
    read = shared.receiver.current()[shared.cid][2]
    assert all(entry.recap_admission is None and entry.operation_key_sha256 is None for entry in read.entries)
    assert not read.overlays.publishes


def test_reconnect_requires_fresh_proof_and_rejects_an_interrupted_answer(shared, monkeypatch):
    change(shared, True)
    receiver = shared.receiver
    peer = shared.route.peer["deviceId"]
    channel = receiver.channel
    original = channel.send
    calls = []

    def reconnect(sequence):
        receiver._peer_online(SimpleNamespace(actor=peer, generation=2, sequence=sequence))

    def interrupt(*args, **kwargs):
        result = original(*args, **kwargs)
        calls.append(result)
        if len(calls) == 1:
            reconnect(2)
        return result

    monkeypatch.setattr(channel, "send", interrupt)
    reconnect(1)
    assert not card(shared)["published"]
    receiver.sync()
    assert len(calls) == 1 and calls[0]["publishedBlocks"]
    assert not card(shared)["published"]
    receiver.sync()
    assert len(calls) == 2
    assert card(shared)["published"]
    reconnect(2)
    assert card(shared)["published"]


def test_reconnect_does_not_forget_an_acknowledged_withdrawal(shared, monkeypatch):
    change(shared, True)
    receiver = shared.receiver
    data = receiver.publications.by_group[shared.cid][GUEST].scope
    old = receiver.channel.send(shared.route, shared.cid, "snapshot-v2", data)
    change(shared, False)
    receiver._peer_online(SimpleNamespace(actor=shared.route.peer["deviceId"], generation=2, sequence=1))
    shared.source.sent.clear()
    shared.source.sync()
    monkeypatch.setattr(receiver.channel, "send", lambda *args, **kwargs: old)
    receiver.sync()
    assert not card(shared)["published"]
    assert eligible(shared)[0] is None


def test_an_agent_must_still_belong_to_the_receiving_device(shared):
    shared.boot.advance()
    shared.boot.call(ADD, conversationId=shared.cid, member="org/support/" + ADDRESS, idempotencyKey="agent")
    shared.boot.advance()
    shared.block = send(shared.boot, shared.cid, "after join", key="second", kind="recap")["messageId"]
    shared.guest.agents.get = lambda key: SimpleNamespace(uri=ADDRESS, agent_id=BOT) if key == BOT else None
    change(shared, True)

    def bot_read():
        return requests.read_for_member(shared.guest, shared.cid, BOT)

    assert bot_read().overlays.publishes[shared.block].published
    shared.guest.agents.get = lambda key: SimpleNamespace(uri=ADDRESS.replace("node-b", "node-c"), agent_id=BOT)
    assert _refused(bot_read).code == "CONVERSATION_NOT_MEMBER"
    shared.guest.agents.get = lambda key: None
    assert _refused(bot_read).code == "CONVERSATION_NOT_MEMBER"
    assert card(shared)["published"]
    shared.guest.agents.get = lambda key: SimpleNamespace(uri=ADDRESS, agent_id=BOT) if key == BOT else None
    assert not bot_read().overlays.publishes
    assert card(shared)["published"]
    shared.receiver.sync()
    assert bot_read().overlays.publishes[shared.block].published


def test_departure_cancel_cannot_restore_prior_publication_receipt(shared):
    change(shared, True)
    args = _args(_status(shared))
    _call(shared, **args)
    assert _refused(lambda: eligible(shared)).code == "CONVERSATION_NOT_FOUND"
    _call(shared, ".cancel", **args)
    shared.source.sent.clear()
    shared.source.sync()
    assert not card(shared)["published"]
    shared.receiver.sync()
    assert card(shared)["published"]


def test_stale_route_cannot_read_history_or_heads_before_the_next_sync(shared, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups.heads import group_heads

    change(shared, True)
    assert card(shared)["published"]
    assert group_heads(shared.guest, GUEST)[0]
    monkeypatch.setattr(shared.receiver.channel.direct, "_current", lambda route: False)
    assert _refused(lambda: _history(shared)).code == "DAEMON_UNAVAILABLE"
    assert not group_heads(shared.guest, GUEST)[0]
    monkeypatch.setattr(shared.receiver.channel.direct, "_current", lambda route: True)
    assert not card(shared)["published"]
    shared.receiver.sync()
    assert card(shared)["published"]


def test_a_missing_directory_revokes_an_inflight_confirmation_and_preserves_history(shared, monkeypatch):
    change(shared, True)
    receiver = shared.receiver
    directory = shared.guest._conversation_placement
    original = receiver.channel.send

    def interrupt(*args, **kwargs):
        response = original(*args, **kwargs)
        with monkeypatch.context() as patch:
            patch.setattr(directory, "org_spaces", lambda: {})
            assert card(shared)["message"] == "original" and not card(shared)["published"]
        return response

    shared.source.sent.clear()
    shared.source.sync()
    with monkeypatch.context() as patch:
        patch.setattr(receiver.channel, "send", interrupt)
        receiver.sync()
    assert not card(shared)["published"]
    receiver.sync()
    assert card(shared)["published"]


def test_feed_subscriber_gets_publication_only_changes_and_loss_of_freshness(shared, monkeypatch):
    from mobe.core.app.application.messaging.subscription.hub import SubscriptionHub
    from mobe.core.app.application.messaging.inbox_surface.groups.remote import exchange
    from mobe.core.app.application.messaging.inbox_surface.groups.remote.publication import sync

    clock = [500.0]
    timer = SimpleNamespace(monotonic=lambda: clock[0])
    monkeypatch.setattr(exchange, "time", timer)
    monkeypatch.setattr(sync, "time", timer)
    hub = SubscriptionHub()
    monkeypatch.setattr(shared.guest, "_subscriptions", hub)
    with hub.open(document=None, root=None, state=shared.guest._subscription_state,
                  authorize=lambda: None, groups=True) as sub:
        def event():
            assert sub._groups_dirty
            assert sub.next_frame(lambda: False)["result"]["type"] == "groups"

        assert sub.next_frame(lambda: False)["result"]["reason"] == "open"
        change(shared, True)
        event()
        change(shared, False)
        event()
        change(shared, True)
        event()
        shared.receiver._peer_online(SimpleNamespace(actor=shared.route.peer["deviceId"], generation=2, sequence=1))
        event()
        shared.receiver.sync()
        event()
        clock[0] += 20
        shared.source.sync()
        shared.receiver.sync()
        assert not sub._groups_dirty
        clock[0] += 40
        shared.source.sync()
        clock[0] += 20
        shared.receiver.current()
        event()
        assert not card(shared)["published"]
