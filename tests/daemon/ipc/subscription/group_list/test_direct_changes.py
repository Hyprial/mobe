"""First visible direct conversation notices (group-list-notice-2026-12-23 §10)."""

import pytest

from mobe.core.domain.messaging.interface import block_path
from tests.daemon.conversations.conversation_support import OWNER_PRINCIPAL
from tests.daemon.conversations.document.document_support import cell_of, record_daemon
from tests.daemon.ipc.subscription.group_list.support import watched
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
