"""A first private or Agent conversation reaches every page (#1309, design group-list-notice-2026-12-23 §10).

A page subscribes under the owner's name (``READER``); its messages are addressed to the bound uid.
"""

from __future__ import annotations

import pytest

from mobe.core.app.composition.conversations import wiring
from mobe.core.domain.messaging.interface import block_path
from tests.daemon.conversations.conversation_support import OWNER_PRINCIPAL
from tests.daemon.conversations.document.document_support import cell_of, record_daemon
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET, pin_owner
from tests.daemon.ipc.subscription.group_list.support import kinds, watched
from tests.support.golden.app import ALPHA, BETA, golden_daemon as golden_daemon

READER = OWNER_PRINCIPAL


@pytest.fixture
def booted(golden_daemon, monkeypatch):
    daemon = record_daemon(golden_daemon, monkeypatch)
    pin_owner(daemon.app, monkeypatch)
    return daemon


def listed(booted):
    return [row["conversationId"] for row in booted.listed(READER)["conversations"]]


def test_the_first_message_sends_one_frame_and_later_ones_none(booted):
    with watched(booted.app, READER) as watch:
        first = booted.send(BOUND_TARGET, BETA, "conv-first", "first")
        booted.settle()
        assert watch.count() == 1
        assert listed(booted) == [cell_of(BOUND_TARGET, BETA, "conv-first")]
        booted.reply(BETA, first, "answer")
        booted.settle()
        booted.send(BOUND_TARGET, BETA, "conv-first", "again")
        booted.settle()
        assert watch.count() == 0
        booted.send(BOUND_TARGET, ALPHA, "conv-second", "second")
        booted.settle()
        assert watch.count() == 1


def test_a_known_conversation_is_not_read_again(booted, monkeypatch):
    booted.send(BOUND_TARGET, BETA, "conv-known", "known")
    booted.settle()
    with watched(booted.app, READER) as watch:
        reads, rows = [], booted.app._group_list._rows
        monkeypatch.setattr(booted.app._group_list, "_rows", lambda asked: reads.append(asked) or rows(asked))
        booted.send(BOUND_TARGET, BETA, "conv-known", "more")
        booted.settle()
        assert watch.count() == 0 and reads == []


def test_a_conversation_the_account_cannot_see_sends_nothing_and_is_read_once(booted, monkeypatch):
    with watched(booted.app, READER) as watch:
        reads, rows = [], booted.app._group_list._rows
        monkeypatch.setattr(booted.app._group_list, "_rows", lambda asked: reads.append(asked) or rows(asked))
        for key in ("one", "two"):
            booted.send(ALPHA, BETA, "conv-agents", key)
            booted.settle()
            assert watch.count() == 0
        assert reads == [frozenset({cell_of(ALPHA, BETA, "conv-agents")})] and listed(booted) == []


def test_a_conversation_file_from_another_device_sends_one_frame_and_is_listed_at_once(booted, monkeypatch):
    booted.send(BOUND_TARGET, ALPHA, "conv-here", "here")
    booted.settle()
    here, there = cell_of(BOUND_TARGET, ALPHA, "conv-here"), cell_of(BOUND_TARGET, BETA, "conv-there")
    assert listed(booted) == [here]
    with watched(booted.app, READER) as watch:
        monkeypatch.setattr(wiring, "notify_history", lambda *args, **kwargs: None)
        message = booted.send(BOUND_TARGET, BETA, "conv-there", "there")
        booted.settle()
        booted.forget(message)
        booted.app._conversation_documents._index = None
        assert watch.count() == 0
        booted.app._notify_replicated_history(block_path(there))
        assert watch.count() == 1 and set(listed(booted)) == {here, there}
        booted.app._notify_replicated_history(block_path(there))
        assert watch.count() == 0


def test_an_unreadable_file_sends_nothing_and_the_notice_follows_once_it_reads(booted, monkeypatch):
    with watched(booted.app, READER) as watch:
        monkeypatch.setattr(wiring, "notify_history", lambda *args, **kwargs: None)
        booted.send(BOUND_TARGET, BETA, "conv-late", "late")
        booted.settle()
        booted.fs.down = True
        booted.app._notify_replicated_history(block_path(cell_of(BOUND_TARGET, BETA, "conv-late")))
        assert kinds(watch.subscription, 1.5) == []
        booted.fs.down = False
        assert watch.arrives() == 1
