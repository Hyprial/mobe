"""Changes of a group kept by another account (design group-list-notice-2026-12-23 §4)."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.app.application.messaging.inbox_surface.groups.heads import group_heads
from mobe.core.app.application.messaging.subscription import _SubscriptionMixin
from mobe.core.app.application.messaging.subscription.hub import SubscriptionHub
from mobe.core.app.composition.conversations import OwnerHomePlacement
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from tests.daemon.conversations.group_messages.group_message_support import send
from tests.daemon.conversations.group_sharing.test_group_peer import _pair
from tests.daemon.conversations.group_sharing.test_remote_members import ADD, _setup
from tests.daemon.ipc.subscription.group_list.support import watched
from tests.support.golden.app import golden_daemon as golden_daemon

GUEST = "user:guest"


@pytest.fixture
def pair(golden_daemon, monkeypatch, tmp_path):
    boot, group = _setup(golden_daemon, monkeypatch)
    source, receiver, _, _ = _pair(boot, monkeypatch)
    fs = LocalOrgFs(author=GUEST, actor_host_factory=lambda: ActorHostCustody(
        owner="orgfs", fallback=standalone_actor_host_registry))
    guest = receiver.app
    guest.state_dir = tmp_path
    guest._consumer_read_keys = lambda address: (address,)
    guest._conversation_placement = OwnerHomePlacement(guest, fs=fs)
    guest._direct_messages = SimpleNamespace(groups=receiver)
    guest._subscription_state = lambda: ("guest-epoch", "serving")
    guest._subscriptions = SubscriptionHub()
    guest._agent_directory_rows = lambda actors: {}
    guest.trusted_owner_uid = lambda: None
    guest.stop_event, guest._restore_done, guest._inbox = threading.Event(), threading.Event(), object()
    guest._restore_done.set()
    try:
        yield SimpleNamespace(boot=boot, group=group, source=source, receiver=receiver, guest=guest)
    finally:
        if not receiver.stop.is_set():
            receiver.close()
        source.close()
        fs.close_effects(timeout=5)


def listed(pair):
    heads, available = group_heads(pair.guest, GUEST)
    assert available
    return [head.conversation_id for head in heads]


def join(pair):
    pair.boot.call(ADD, conversationId=pair.group, member="org/support/" + GUEST, idempotencyKey="add")
    pair.source.sync()


def test_being_added_messages_and_being_removed(pair):
    with watched(pair.guest, GUEST) as watch:
        assert listed(pair) == []
        join(pair)
        assert watch.count() == 1 and listed(pair) == [pair.group]
        for number in range(3):
            pair.boot.advance()
            send(pair.boot, pair.group, f"message {number}", key=f"message-{number}")
            pair.source.sync()
        assert watch.count() == 0
        pair.boot.advance()
        pair.boot.call("conversations.members.remove", conversationId=pair.group, memberId=GUEST, idempotencyKey="remove")
        pair.source.sync()
        assert watch.count() == 1 and listed(pair) == []


@pytest.mark.parametrize("reason", ["expired", "route"])
def test_a_snapshot_that_expires_or_loses_its_route_sends_one_frame(pair, monkeypatch, reason):
    with watched(pair.guest, GUEST) as watch:
        join(pair)
        assert watch.count() == 1
        if reason == "expired":
            with pair.receiver.lock:
                stamp, *view = pair.receiver.views[pair.group]
                pair.receiver.views[pair.group] = (stamp - 61, *view)
        else:
            monkeypatch.setattr(pair.receiver.channel.direct, "_current", lambda route: False)
            pair.receiver._prune_views()
        assert listed(pair) == []
        assert watch.count() == 1


def test_closing_the_group_channel_sends_one_frame(pair):
    with watched(pair.guest, GUEST) as watch:
        join(pair)
        assert watch.count() == 1
        pair.receiver.close()
        assert watch.count() == 1 and listed(pair) == []


def test_a_message_while_the_group_is_open_still_sends_no_groups_frame(pair):
    params = {"from": GUEST, "conversationId": pair.group, "groups": True}
    pair.guest._history_caller = lambda *args: SimpleNamespace(subject=GUEST)
    with watched(pair.guest, GUEST) as watch:
        join(pair)
        assert watch.count() == 1
        with _SubscriptionMixin.open_subscription(pair.guest, params, authorize=lambda: True, agent_list=True) as stream:
            seen = []
            deadline = time.monotonic() + 1
            assert stream.next_frame(lambda: False)["result"]["reason"] == "open"
            pair.boot.advance()
            send(pair.boot, pair.group, "while reading", key="while-reading")
            pair.source.sync()
            while (frame := stream.next_frame(lambda: time.monotonic() >= deadline)) is not None:
                seen.append(frame["result"]["type"])
            assert seen == ["reset"]
