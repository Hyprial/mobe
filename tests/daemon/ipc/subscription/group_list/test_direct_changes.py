"""First visible direct conversation notices (group-list-notice-2026-12-23 §10)."""

import json

import pytest

from mobe.core.app.application.messaging.subscription import close_agent_directory, start_agent_directory
from mobe.core.domain.messaging.conversations import ConversationDocuments
from mobe.core.domain.messaging.interface import block_path
from tests.daemon.conversations.conversation_support import OWNER_PRINCIPAL
from tests.daemon.conversations.document.document_support import RecordDaemon, cell_of, record_daemon
from tests.daemon.conversations.group_messages.group_message_support import group_daemon, make_group
from tests.daemon.ipc.subscription.group_list.support import watched, within
from tests.daemon.transport.inbox.test_direct_peer import people as people
from tests.daemon.transport.inbox.test_history_receipt import send
from tests.support.golden.app import ALPHA, BETA, golden_daemon as golden_daemon


@pytest.mark.parametrize("replicated", [False, True])
def test_first_visible_document_changes_the_directory_once(golden_daemon, monkeypatch, replicated):
    booted = record_daemon(golden_daemon, monkeypatch)
    app = booted.app
    cell = cell_of(OWNER_PRINCIPAL, ALPHA, "new-chat")
    with watched(app, OWNER_PRINCIPAL) as watch:
        booted.send(ALPHA, BETA, "private", "unrelated")
        booted.settle()
        assert watch.count() == 0
        for index in range(2):
            booted.send(OWNER_PRINCIPAL, ALPHA, "new-chat", f"message-{index}")
            if replicated:
                with monkeypatch.context() as patch:
                    patch.setattr("mobe.core.app.composition.conversations.wiring.notify_history", lambda *a, **kw: None)
                    booted.settle()
                assert watch.count() == 0
                app._notify_replicated_history(block_path(cell))
            else:
                booted.settle()
            assert watch.count() == (1 if index == 0 else 0)


def test_first_incoming_user_conversation_notifies_the_bound_owner_after_recording(people, monkeypatch):
    sender, reader = people
    owner = "user:" + reader.owner
    monkeypatch.setattr(reader._conversation_placement, "_fs", reader._require_orgfs_runtime().facade)
    with watched(reader, owner) as watch:
        receipt = send(sender)
        assert watch.count() == 0
        assert not reader._conversation_recorder.run_once().failed
        assert watch.count() == 1
        listed = reader.handle("conversations.list", {"from": owner}, _trusted_message_origin="ipc")
        assert [row["lastMessageId"] for row in listed["conversations"]] == [receipt["messageId"]]


@pytest.mark.parametrize("failure", ["read", "sources"])
def test_unreadable_direct_does_not_block_groups_and_recovers_once(golden_daemon, monkeypatch, failure):
    groups = group_daemon(golden_daemon, monkeypatch)
    booted = RecordDaemon(groups.daemon, groups.app._conversation_recorder, groups.fs)
    peer = groups.address("alpha")
    booted.send(OWNER_PRINCIPAL, peer, "offline", "first")
    booted.settle()
    path = block_path(cell_of(OWNER_PRINCIPAL, peer, "offline"))
    read = groups.fs.read_text
    failed = []

    def flaky(space, name):
        if name == path:
            failed.append(name)
            if failure == "read":
                raise OSError("one unreadable document")
            text, version = read(space, name)
            blocks = json.loads(text)
            for key, raw in blocks.items():
                blocks[key] = json.dumps({**json.loads(raw), "sources": None})
            return json.dumps(blocks), version
        return read(space, name)

    monkeypatch.setattr(groups.fs, "read_text", flaky)
    with watched(groups.app, OWNER_PRINCIPAL) as watch:
        assert failed
        group = make_group(groups, ("alpha",))
        assert watch.count() == 1
        groups.advance()
        groups.call("conversations.members.add", conversationId=group, member="beta", idempotencyKey="add")
        assert watch.count() == 1
        monkeypatch.setattr(groups.fs, "read_text", read)
        assert watch.arrives() == 1
        groups.app._notify_replicated_history(path)
        assert watch.count() == 0


@pytest.mark.parametrize("warm", [False, True])
def test_first_list_keeps_healthy_remote_direct_while_another_retries(golden_daemon, monkeypatch, warm):
    booted = record_daemon(golden_daemon, monkeypatch)
    app = booted.app
    placement = app._conversation_placement
    now = [0.0]
    app._conversation_documents_for = placement
    app._conversation_documents = ConversationDocuments(
        fs=lambda: booted.fs, spaces=lambda fs: placement.read_spaces(fs, OWNER_PRINCIPAL),
        index=None, clock=lambda: now[0], sweep_s=30.0,
    )
    if warm:
        assert booted.listed(OWNER_PRINCIPAL)["conversations"] == []
        now[0] = 31.0
    missing = booted.send(OWNER_PRINCIPAL, ALPHA, "missing", "delayed")
    healthy = booted.send(OWNER_PRINCIPAL, BETA, "remote", "visible")
    booted.settle()
    booted.forget(missing, healthy)
    path = block_path(cell_of(OWNER_PRINCIPAL, ALPHA, "missing"))
    read = booted.fs.read_text

    def flaky(space, name):
        if name == path:
            raise OSError("one unreadable document")
        return read(space, name)

    monkeypatch.setattr(booted.fs, "read_text", flaky)
    with watched(app, OWNER_PRINCIPAL) as watch:
        for _ in range(2):
            listed = booted.listed(OWNER_PRINCIPAL)
            assert [row["lastMessageId"] for row in listed["conversations"]] == [healthy]
            assert listed["recordAvailable"] is False
        assert watch.count() == 0
        monkeypatch.setattr(booted.fs, "read_text", read)
        assert watch.arrives() == 1
        listed = booted.listed(OWNER_PRINCIPAL)
        assert listed["recordAvailable"] is True
        assert sorted(row["lastMessageId"] for row in listed["conversations"]) == sorted([missing, healthy])
        app._notify_replicated_history(path)
        assert watch.count() == 0


def test_reopen_reads_a_remote_only_direct_before_the_cached_sweep(golden_daemon, monkeypatch):
    booted = record_daemon(golden_daemon, monkeypatch)
    app = booted.app
    placement = app._conversation_placement
    app._conversation_documents_for = placement
    app._conversation_documents = ConversationDocuments(
        fs=lambda: booted.fs, spaces=lambda fs: placement.read_spaces(fs, OWNER_PRINCIPAL),
        index=None, clock=lambda: 0.0,
    )

    def subscribe():
        return app.open_subscription(
            {"from": OWNER_PRINCIPAL, "groups": True}, authorize=lambda: True, agent_list=True,
        )

    start_agent_directory(app)
    try:
        with subscribe() as first:
            assert first.next_frame(within(5))["result"]["reason"] == "open"
            assert booted.listed(OWNER_PRINCIPAL)["conversations"] == []
        sent = booted.send(OWNER_PRINCIPAL, ALPHA, "remote", "new")
        booted.settle()
        booted.forget(sent)
        app._notify_replicated_history(block_path(cell_of(OWNER_PRINCIPAL, ALPHA, "remote")))
        with subscribe() as reopened:
            assert reopened.next_frame(within(5))["result"]["reason"] == "open"
            listed = booted.listed(OWNER_PRINCIPAL)
            assert [row["lastMessageId"] for row in listed["conversations"]] == [sent]
    finally:
        close_agent_directory(app, timeout=5)
