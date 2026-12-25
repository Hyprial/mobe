"""Changes of the groups this account keeps (design group-list-notice-2026-12-23 §4), each through its real writer."""

from __future__ import annotations

import contextlib
from dataclasses import replace
import threading
import time

import pytest

from mobe.core.app.application.messaging.inbox_surface.groups import requests
from mobe.core.app.application.messaging.subscription import group_list
from mobe.core.domain.messaging.conversations.groups import GroupLog
from mobe.core.domain.messaging.interface import block_path
from tests.daemon.conversations.group_messages.group_message_support import OWNER, group_daemon, handle, make_group, send
from tests.daemon.ipc.subscription.group_list.support import kinds, watched, within
from tests.support.golden.app import golden_daemon as golden_daemon


@pytest.fixture
def booted(golden_daemon, monkeypatch):
    return group_daemon(golden_daemon, monkeypatch)


@contextlib.contextmanager
def written_elsewhere(app, group=None):
    """What another device of the account writes arrives as a file, with the replication signal alone."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(requests, "notify_history", lambda *args, **kwargs: None)
        written = [] if group is None else [group]
        yield written
    for name in written:
        app._notify_replicated_history(block_path(name))


def add(booted, group, member, key):
    booted.advance()
    return handle(booted, "conversations.members.add", conversationId=group, member=member, idempotencyKey=key)


def remove(booted, group, member, key, who=OWNER):
    booted.advance()
    return handle(booted, "conversations.members.remove", who, conversationId=group,
                  memberId=booted.agent_id(member), idempotencyKey=key)


def test_creating_adding_removing_and_leaving_send_exactly_one_frame_each(booted):
    with watched(booted.app, OWNER) as watch:
        group = make_group(booted, ("alpha",))
        assert watch.count() == 1
        assert [row["conversationId"] for row in booted.listed(kinds=["group"])["conversations"]] == [group]
        add(booted, group, "beta", "add")
        assert watch.count() == 1
        remove(booted, group, "beta", "remove")
        assert watch.count() == 1
        remove(booted, group, "alpha", "leave", who="alpha")
        assert watch.count() == 1


def test_a_new_conversation_inside_a_group_sends_one_frame(booted):
    group = make_group(booted)
    with watched(booted.app, OWNER) as watch:
        booted.advance()
        child = handle(booted, "conversations.group.create", groupId=group, title="topic", idempotencyKey="child")
        assert watch.count() == 1
        send(booted, child["conversationId"], "inside", key="inside")
        assert watch.count() == 0


def test_ordinary_messages_send_nothing_and_read_no_group(booted, monkeypatch):
    group = make_group(booted)
    with watched(booted.app, OWNER) as watch:
        reads, read = [], booted.app._group_list._rows
        monkeypatch.setattr(booted.app._group_list, "_rows", lambda groups: reads.append(groups) or read(groups))
        for number in range(3):
            booted.advance()
            send(booted, group, f"message {number}", key=f"message-{number}")
        assert watch.count() == 0
        assert reads == []


def test_a_message_in_a_group_the_account_is_not_in_reads_that_group_alone(booted, monkeypatch):
    group, read = make_group(booted, ("alpha",)), group_list._row
    monkeypatch.setattr(group_list, "_row", lambda log, name, member: None if name == group else read(log, name, member))
    make_group(booted, ("beta",), key="other")
    with watched(booted.app, OWNER) as watch:
        reads, rows = [], booted.app._group_list._rows
        monkeypatch.setattr(booted.app._group_list, "_rows", lambda groups: reads.append(groups) or rows(groups))
        with written_elsewhere(booted.app, group):
            send(booted, group, "not for this account", key="elsewhere")
        assert watch.count() == 0
        assert reads == [frozenset({group})]


def test_a_group_file_from_another_device_sends_one_frame_and_its_messages_none(booted):
    with watched(booted.app, OWNER) as watch:
        with written_elsewhere(booted.app) as written:
            group = make_group(booted, ("alpha",))
            written.append(group)
        assert watch.count() == 1
        with written_elsewhere(booted.app, group):
            booted.advance()
            send(booted, group, "from the other device", key="other")
        assert watch.count() == 0
        with written_elsewhere(booted.app, group):
            add(booted, group, "beta", "other-add")
        assert watch.count() == 1


def test_a_renamed_group_sends_one_frame(booted, monkeypatch):
    group = make_group(booted)
    read = GroupLog.read_status
    with watched(booted.app, OWNER) as watch:
        def renamed(log, name):
            found = read(log, name)
            return replace(found, state=replace(found.state, title="renamed"))

        monkeypatch.setattr(GroupLog, "read_status", renamed)
        booted.app._group_list.notice(group)
        assert watch.count() == 1


def test_unreadable_storage_sends_nothing_and_the_change_follows_once_it_reads(booted):
    group = make_group(booted, ("alpha",))
    with watched(booted.app, OWNER) as watch:
        with written_elsewhere(booted.app):
            add(booted, group, "beta", "add")
        booted.fs.down = True
        booted.app._group_list.notice(group)
        assert kinds(watch.subscription, 1.5) == []
        booted.app._group_list.notice()
        assert kinds(watch.subscription, 1.5) == []
        booted.fs.down = False
        assert watch.arrives() == 1


def test_a_group_whose_content_is_missing_keeps_its_place_and_holds_back_no_other(booted, monkeypatch):
    held, other = make_group(booted, ("alpha",), key="held"), make_group(booted, ("alpha",), key="other")
    pending, read = {held}, GroupLog.read_status
    monkeypatch.setattr(GroupLog, "read_status", lambda log, name: replace(read(log, name), pending=name in pending))
    pending.clear()
    with watched(booted.app, OWNER) as watch:
        pending.add(held)
        with written_elsewhere(booted.app):
            pending.clear()
            add(booted, held, "beta", "add")
            pending.add(held)
        booted.app._group_list.notice()
        assert watch.count() == 0
        add(booted, other, "beta", "add-other")
        assert watch.count() == 1
        pending.clear()
        assert watch.arrives() == 1


def test_a_group_unreadable_since_the_baseline_does_not_delay_the_open_frame(booted, monkeypatch):
    group = make_group(booted)
    read = GroupLog.read_status
    monkeypatch.setattr(GroupLog, "read_status", lambda log, name: replace(read(log, name), pending=True))
    started = time.monotonic()
    with watched(booted.app, OWNER) as watch:
        assert time.monotonic() - started < 1.5
        assert watch.count() == 0
        monkeypatch.setattr(GroupLog, "read_status", read)
        assert watch.subscription.next_frame(within(10))["result"]["type"] == "groups"
        assert booted.app._group_list.flush() and group in booted.app._group_list._digests


def test_nothing_is_read_unless_a_subscription_asked_and_never_in_the_writer(booted, monkeypatch):
    app = booted.app
    with watched(app, OWNER):
        pass
    from mobe.core.app.application.messaging.subscription import start_agent_directory

    app._agent_directory = app._group_list = None
    start_agent_directory(app)
    threads, read = [], app._group_list._rows
    monkeypatch.setattr(app._group_list, "_rows",
                        lambda groups: threads.append(threading.current_thread().name) or read(groups))
    with app.open_subscription({"from": OWNER, "agents": True}, authorize=lambda: True, agent_list=True) as stream:
        assert stream.next_frame(within(5))["result"]["reason"] == "open"
        make_group(booted, key="unwatched")
        assert app._group_list.flush() and kinds(stream) == [] and threads == []
        with app.open_subscription({"from": OWNER, "groups": True}, authorize=lambda: True, agent_list=True) as asked:
            assert threads == ["group-list-revision"]
            assert kinds(asked) == ["reset"]
            make_group(booted, key="watched")
            assert app._group_list.flush() and kinds(asked) == ["groups"]
    assert set(threads) == {"group-list-revision"}
