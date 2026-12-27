"""The real store has what the port ``EntryStore`` says, and conversations need no more (#2636)."""

from __future__ import annotations

from dataclasses import fields
import inspect
from types import SimpleNamespace

import pytest

from mobe.core.domain.messaging.conversations.interface import open_conversations
from mobe.core.edge.adapters.storage.replicated_spaces import ChangeEvent, NodeInfo
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import LocalOrgFs
from mobe.core.runtime.ports import EntryChange, EntryStore, StoredNode
from tests.daemon.conversations.shared.shared_support import ANN, BOB, Device, Placement, texts

METHODS = ("entry_keys", "listdir", "mkdir", "put_entry", "read_entries", "watch")


def members(port: type) -> set[str]:
    return {name for name in vars(port) if not name.startswith("_")}


def differences(port: type, store: type) -> list[str]:
    """Methods a caller of the port cannot call in the same way on the store."""

    found = []
    for name in sorted(members(port)):
        if (method := getattr(store, name, None)) is None:
            found.append(f"{name}: missing")
            continue
        asked = inspect.signature(getattr(port, name)).parameters
        given = inspect.signature(method).parameters
        shape = [(item.name, item.kind, item.default) for item in asked.values()]
        same = [(item.name, item.kind, item.default) for item in given.values() if item.name in asked]
        extra = [
            item.name for item in given.values()
            if item.name not in asked and item.default is item.empty
            and item.kind not in (item.VAR_POSITIONAL, item.VAR_KEYWORD)
        ]
        if shape != same or extra:
            found.append(f"{name}: other parameters")
    return found


def test_the_real_store_has_every_method_of_the_port() -> None:
    assert members(EntryStore) == set(METHODS)
    assert differences(EntryStore, LocalOrgFs) == []
    assert members(StoredNode) <= {item.name for item in fields(NodeInfo)}
    assert members(EntryChange) <= {item.name for item in fields(ChangeEvent)}


def test_a_store_that_differs_is_noticed() -> None:
    class Other(LocalOrgFs):
        mkdir = None

        def put_entry(self, space_id, node, key, value):
            raise NotImplementedError

        def entry_keys(self, space_id, node, limit):
            raise NotImplementedError

    assert differences(EntryStore, Other) == [
        "entry_keys: other parameters", "mkdir: missing", "put_entry: other parameters"]


@pytest.fixture
def device(tmp_path):
    made = Device(tmp_path, "mac")
    yield made
    made.close()


def test_conversations_work_with_nothing_but_the_port(device, tmp_path) -> None:
    fs = device.node.fs
    port = SimpleNamespace(**{name: getattr(fs, name) for name in METHODS})
    talk, close = open_conversations(
        Placement(port, device.space), tmp_path / "port.sqlite3", device="mac", clock_ms=device.clock
    )
    try:
        told: list[str] = []
        talk.watch(told.append)
        sent = talk.send(ANN, BOB, "one", operation="1")
        talk.edit(ANN, sent.id, "two", operation="2")
        talk.mark(BOB, sent.id, "like", operation="3")
        assert texts(talk.history(BOB, ANN)) == ["two"]
        waiting = talk.updates(BOB)
        assert texts(waiting) == ["two"]
        talk.done(BOB, waiting[0].position, operation="4")
        assert talk.updates(BOB) == ()
        assert set(told) == {sent.conversation}
    finally:
        close()
