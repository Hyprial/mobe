"""A restarted reader asks no one to join again. Only a live grant gets a fresh view."""

from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.inbox_surface.groups.remote import exchange
from mobe.core.runtime.ports import ActorOnlineTransition
from tests.daemon.conversations.group_sharing.removed_reason.test_removed_reason import _leave
from tests.daemon.conversations.group_sharing.test_group_peer import _pair
from tests.daemon.conversations.group_sharing.test_remote_members import ADD, GUEST, REMOVE, _setup
from tests.support.golden.app import golden_daemon as golden_daemon


class Directory:
    def __init__(self):
        self.listeners = []

    def observe_actor_online(self, callback):
        self.listeners.append(callback)
        return lambda: self.listeners.remove(callback)

    def online(self, actor="node-b", generation=1, sequence=2):
        for callback in self.listeners:
            callback(ActorOnlineTransition(generation, actor, sequence))


@pytest.fixture
def shared(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    directory = Directory()
    now = [100]
    monkeypatch.setattr(exchange, "time", SimpleNamespace(monotonic=lambda: now[0]))
    with monkeypatch.context() as patch:
        patch.setattr(boot.app, "_directory", directory, raising=False)
        source, reader, _, bus = _pair(boot, monkeypatch)
    try:
        boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="join")
        source.sync()
        assert cid in reader.current()
        source.changed.clear()
        reader.close()
        reader = exchange.GroupExchange(reader.channel.direct, reader.local)
        reader.app._direct_messages = SimpleNamespace(groups=reader, close=reader.close)
        assert not reader.current()
        now[0] += 1
        yield boot, cid, directory, source, reader, bus, now
    finally:
        source.close()
        reader.close()
    assert not directory.listeners


def test_reconnect_refreshes_only_the_member_and_only_once_per_transition(shared):
    _, cid, directory, source, reader, bus, now = shared
    count = len(bus.frames)
    directory.online("other-device")
    assert not source.changed.is_set()
    source.sync()
    assert not reader.current()
    directory.online()
    assert len(bus.frames) == count
    source.sync()
    assert cid in reader.current()
    assert source.changed.is_set()
    source.changed.clear()
    directory.online()
    directory.online(sequence=1)
    assert not source.changed.is_set()
    source.sync()
    assert len(bus.frames) == count + 1
    directory.online(generation=2, sequence=1)
    source.sync()
    assert len(bus.frames) == count + 2
    now[0] += 20
    source.sync()
    assert len(bus.frames) == count + 3


@pytest.mark.parametrize("failure", ["read", "ack"])
def test_unconfirmed_resend_is_retried_before_regular_refresh(shared, monkeypatch, failure):
    _, cid, directory, source, reader, _, _ = shared

    def unavailable(cid):
        raise OSError

    directory.online()
    with monkeypatch.context() as patch:
        if failure == "read":
            patch.setattr(source.local(), "read_status", unavailable)
        else:
            patch.setattr(source.channel, "send", lambda *args: False)
        source.sync()
        assert not reader.current()
    source.sync()
    assert cid in reader.current()


@pytest.mark.parametrize("notice", ["removed", "left"])
def test_reconnect_cannot_restore_an_ended_grant(shared, monkeypatch, notice):
    boot, cid, directory, source, reader, _, _ = shared
    directory.online()
    actions = []
    monkeypatch.setattr(source.channel, "send", lambda _, cid, action, data: actions.append(action))
    if notice == "removed":
        boot.advance()
        boot.call(REMOVE, conversationId=cid, memberId="user:guest", idempotencyKey="remove")
        source.sync()
    else:
        _leave(SimpleNamespace(boot=boot, cid=cid, source=source))
    assert actions == [notice, "withdraw"]
    assert not reader.current()


def test_no_observer_slot_keeps_the_regular_refresh(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    now = [100]
    monkeypatch.setattr(exchange, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def busy(callback):
        raise RuntimeError

    with monkeypatch.context() as patch:
        patch.setattr(boot.app, "_directory", SimpleNamespace(observe_actor_online=busy), raising=False)
        source, reader, _, bus = _pair(boot, monkeypatch)
    try:
        boot.call(ADD, conversationId=cid, member=GUEST, idempotencyKey="join")
        source.sync()
        count = len(bus.frames)
        now[0] += 19
        source.sync()
        assert len(bus.frames) == count
        now[0] += 1
        source.sync()
        assert cid in reader.current()
        assert len(bus.frames) == count + 1
    finally:
        source.close()
        reader.close()
