"""A first private or Agent conversation reaches every page (#1309, design group-list-notice-2026-12-23 §10).

A page subscribes under the owner's name (``READER``); its messages are addressed to the bound uid.
``elsewhere`` writes a conversation file the way another device's copy arrives: no local signal, no queue
row and no row in the local record index.
"""

from __future__ import annotations

import json

import pytest

from mobe.core.app.application.messaging.subscription import _SubscriptionMixin
from mobe.core.app.composition.conversations import wiring
from mobe.core.domain.messaging.interface import block_path
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from tests.daemon.conversations.conversation_support import OWNER_PRINCIPAL
from tests.daemon.conversations.document.document_support import cell_of, record_daemon
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET, pin_owner
from tests.daemon.ipc.subscription.group_list.support import kinds, watched, within
from tests.support.golden.app import ALPHA, BETA, GAMMA, golden_daemon as golden_daemon

READER = OWNER_PRINCIPAL


@pytest.fixture
def booted(golden_daemon, monkeypatch):
    daemon = record_daemon(golden_daemon, monkeypatch)
    pin_owner(daemon.app, monkeypatch)
    return daemon


def listed(booted):
    return {row["conversationId"] for row in booted.listed(READER)["conversations"]}


def elsewhere(booted, agent, name):
    listed(booted)
    booted.app._conversation_documents._index = None
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(wiring, "notify_history", lambda *args, **kwargs: None)
        message = booted.send(BOUND_TARGET, agent, name, name)
        booted.settle()
    booted.forget(message)
    return cell_of(BOUND_TARGET, agent, name)


def arrive(booted, *cells):
    for cell in cells:
        booted.app._notify_replicated_history(block_path(cell))


def reads_counted(booted, monkeypatch):
    reads, rows = [], booted.app._group_list._rows
    monkeypatch.setattr(booted.app._group_list, "_rows", lambda asked: reads.append(asked) or rows(asked))
    return reads


def refuse(booted, monkeypatch, cell, code):
    read = booted.fs.inner.read_text

    def read_text(space, path, *args, **kwargs):
        if path != block_path(cell):
            return read(space, path, *args, **kwargs)
        if code != "malformed":
            raise OrgFsError(code, {"message": "refused by the test"})
        text, version = read(space, path, *args, **kwargs)
        broken = {key: json.dumps({**json.loads(value), "sources": 5}) for key, value in json.loads(text).items()}
        return json.dumps(broken), version

    monkeypatch.setattr(booted.fs, "read_text", read_text, raising=False)
    return lambda: monkeypatch.setattr(booted.fs, "read_text", read)


def test_the_first_message_sends_one_frame_once_it_is_in_the_file_and_later_ones_none(booted):
    with watched(booted.app, READER) as watch:
        first = booted.send(BOUND_TARGET, BETA, "conv-first", "first")
        assert watch.count() == 0
        booted.settle()
        assert watch.count() == 1
        assert listed(booted) == {cell_of(BOUND_TARGET, BETA, "conv-first")}
        booted.reply(BETA, first, "answer")
        booted.settle()
        booted.send(BOUND_TARGET, BETA, "conv-first", "again")
        booted.settle()
        assert watch.count() == 0
        booted.send(BOUND_TARGET, ALPHA, "conv-second", "second")
        booted.settle()
        assert watch.count() == 1


def test_a_first_message_from_the_other_side_reaches_every_page(booted):
    with watched(booted.app, READER) as watch, _SubscriptionMixin.open_subscription(
        booted.app, {"from": READER, "groups": True}, authorize=lambda: True, agent_list=True,
    ) as other:
        assert other.next_frame(within(5))["result"]["reason"] == "open"
        booted.send(BETA, BOUND_TARGET, "conv-from-them", "hello")
        booted.settle()
        assert watch.count() == 1 and kinds(other) == ["groups"]
        assert listed(booted) == {cell_of(BETA, BOUND_TARGET, "conv-from-them")}


def test_a_known_conversation_is_not_read_again(booted, monkeypatch):
    booted.send(BOUND_TARGET, BETA, "conv-known", "known")
    booted.settle()
    with watched(booted.app, READER) as watch:
        reads = reads_counted(booted, monkeypatch)
        booted.send(BOUND_TARGET, BETA, "conv-known", "more")
        booted.settle()
        assert watch.count() == 0 and reads == []


def test_a_conversation_the_account_cannot_see_sends_nothing_and_is_read_once(booted):
    with watched(booted.app, READER) as watch:
        documents, reads = booted.app._conversation_documents, []
        for key in ("one", "two", "three"):
            booted.send(ALPHA, BETA, "conv-agents", key)
            booted.settle()
            assert watch.count() == 0
            reads.append(documents.reads)
        assert reads == [1, 1, 1] and listed(booted) == set()


def test_a_conversation_hidden_only_until_sign_in_is_announced_by_its_next_message(booted, monkeypatch):
    keys = booted.app._consumer_read_keys
    with watched(booted.app, READER) as watch:
        monkeypatch.setattr(booted.app, "_consumer_read_keys", lambda address: (address,))
        booted.send(BOUND_TARGET, BETA, "conv-sign-in", "before")
        booted.settle()
        assert watch.count() == 0
        monkeypatch.setattr(booted.app, "_consumer_read_keys", keys)
        booted.send(BOUND_TARGET, BETA, "conv-sign-in", "after")
        booted.settle()
        assert watch.count() == 1


def test_a_conversation_file_from_another_device_sends_one_frame_and_is_listed_at_once(booted):
    with watched(booted.app, READER) as watch:
        there = elsewhere(booted, BETA, "conv-there")
        assert watch.count() == 0
        arrive(booted, there)
        assert watch.count() == 1 and listed(booted) == {there}
        arrive(booted, there)
        assert watch.count() == 0


def test_a_file_that_arrived_while_no_page_was_open_is_listed_when_one_opens(booted):
    there = elsewhere(booted, BETA, "conv-while-closed")
    arrive(booted, there)
    assert listed(booted) == {there}
    with watched(booted.app, READER) as watch:
        assert listed(booted) == {there}
        arrive(booted, there)
        assert watch.count() == 0


@pytest.mark.parametrize("code", ["content-pending", "unavailable", "malformed"])
def test_a_file_that_cannot_be_read_yet_is_announced_later_and_holds_back_no_other(booted, monkeypatch, code):
    with watched(booted.app, READER) as watch:
        late, ready = elsewhere(booted, BETA, "conv-late"), elsewhere(booted, GAMMA, "conv-ready")
        restore = refuse(booted, monkeypatch, late, code)
        with booted.app._group_list.batch():
            arrive(booted, late, ready)
        assert watch.count() == 1
        assert kinds(watch.subscription, 1.5) == []
        restore()
        assert watch.arrives() == 1 and listed(booted) == {late, ready}


def test_a_page_opened_while_the_record_cannot_be_read_is_told_once_it_can(booted, monkeypatch):
    late = elsewhere(booted, BETA, "conv-at-open")
    restore = refuse(booted, monkeypatch, late, "unavailable")
    arrive(booted, late)
    with watched(booted.app, READER) as watch:
        assert kinds(watch.subscription, 0.3) == []
        restore()
        assert watch.arrives() == 1 and listed(booted) == {late}


def test_a_conversation_without_a_message_is_not_read_again_and_again(booted, monkeypatch):
    with watched(booted.app, READER) as watch:
        reads = reads_counted(booted, monkeypatch)
        empty = cell_of(BOUND_TARGET, BETA, "conv-empty")
        arrive(booted, empty)
        assert watch.count() == 0
        assert kinds(watch.subscription, 2.5) == [] and reads == [frozenset({empty})]
