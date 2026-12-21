# Decisions (slice #1667, design group-share-incremental §2.2):
# - pycrdt 0.14.9 binds a subscription to the thread that made it.  Released
#   with its map on another thread it leaks and goes on firing (KP-485), so these
#   tests load on one thread and swap, evict and write on others, many times.
# - ``Subscriptions`` counts at the ``observe`` and ``unobserve`` calls and
#   wraps each callback, so a callback after its release is seen even though
#   the journal would only record a harmless extra key.
"""No subscription outlives one change, whichever threads handle the document."""

from __future__ import annotations

import gc
import sys
import threading
from typing import Any, Callable, Iterator

import pytest
from pycrdt import Doc, Map

from mobe.core.edge.adapters.storage.replicated_spaces.document.journal import BlockJournal

from tests.daemon.orgfs.change_feed.support import create, group, update
from tests.daemon.orgfs.coordinator.support import OWNER, Node, doc_id_of

G1 = group("g1")
ROUNDS = 200


class Subscriptions:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.live: dict[int, int] = {}
        self.made = 0
        self.most = 0
        self.wrong: list[str] = []
        self.fired = 0
        observe, unobserve, outer = Map.observe, Map.unobserve, self

        def subscribe(self: Map, callback: Callable[[Any], None]) -> Any:
            outer.made += 1
            number, thread = outer.made, threading.get_ident()

            def called(event: Any) -> None:
                outer.fired += 1
                if number not in {entry[0] for entry in released.values()}:
                    outer.wrong.append("fired after its release")
                callback(event)

            released = outer._numbers
            subscription = observe(self, called)
            released[id(subscription)] = (number, thread)
            outer.live[number] = thread
            outer.most = max(outer.most, len(outer.live))
            return subscription

        def release(self: Map, subscription: Any) -> None:
            number, thread = outer._numbers.pop(id(subscription))
            if thread != threading.get_ident():
                outer.wrong.append("released on another thread")
            del outer.live[number]
            unobserve(self, subscription)

        self._numbers: dict[int, tuple[int, int]] = {}
        monkeypatch.setattr(Map, "observe", subscribe)
        monkeypatch.setattr(Map, "unobserve", release)


def _on_a_new_thread(work: Callable[[], Any]) -> Any:
    box: list[Any] = []
    thread = threading.Thread(target=lambda: box.append(work()))
    thread.start()
    thread.join(10.0)
    assert box, "the work on the other thread failed"
    return box[0]


@pytest.fixture
def node() -> Iterator[Node]:
    made = Node(OWNER, "node-a", content_capacity=2)
    yield made
    made.close()


def test_loading_swapping_and_evicting_on_other_threads_leaves_no_subscription(
    node: Node, monkeypatch: pytest.MonkeyPatch
) -> None:
    unraisable: list[Any] = []
    monkeypatch.setattr(sys, "unraisablehook", lambda args: unraisable.append(repr(args.exc_value)))
    counted = Subscriptions(monkeypatch)
    fs = node.fs
    space_id = fs.create_space("team").space_id
    fs.mkdir(space_id, "conversations")
    blocks = {"a": "0"}
    create(fs, space_id, G1, **blocks)
    doc_id, registry = doc_id_of(fs, space_id, G1), fs._registry(space_id)
    for name in ("x1", "x2"):
        fs.write_text(space_id, f"{name}.txt", name)
    first = fs.read_blocks_since(space_id, G1, None)
    cursor, known = first.cursor, dict(first.blocks)

    def swap() -> bool:
        with fs._space_lock(space_id):
            return bool(registry.export_and_swap(doc_id))

    def evict() -> bool:
        with fs._space_lock(space_id):
            for name in ("x1", "x2"):
                registry.content(doc_id_of(fs, space_id, f"{name}.txt"))
            return registry.loaded(doc_id) is None

    for index in range(ROUNDS):
        _on_a_new_thread(lambda: fs.read_blocks_since(space_id, G1, None))
        if index % 2:
            assert swap()
        if index % 3 == 0:
            assert _on_a_new_thread(evict)
        blocks[f"k{index % 7}"] = str(index)
        if index % 5 == 0:
            blocks.pop(f"k{(index + 3) % 7}", None)
        update(fs, space_id, G1, **blocks)
        read = _on_a_new_thread(lambda: fs.read_blocks_since(space_id, G1, cursor))
        assert not read.full and set(read.blocks) | read.removed
        cursor = read.cursor
        known.update(read.blocks)
        for key in read.removed:
            known.pop(key, None)
    gc.collect()
    assert known == blocks == dict(fs.read_blocks_since(space_id, G1, None).blocks)
    assert (counted.most, counted.live, counted.wrong, unraisable) == (1, {}, [], [])
    assert counted.made >= ROUNDS and counted.fired >= ROUNDS


def test_a_change_that_raises_keeps_its_names_and_leaves_no_subscription(monkeypatch: pytest.MonkeyPatch) -> None:
    counted = Subscriptions(monkeypatch)
    journal, doc = BlockJournal(), Doc()
    blocks = doc.get("blocks", type=Map)
    blocks["a"] = "1"
    with pytest.raises(RuntimeError), journal.recording("doc-1", doc):
        blocks["b"] = "2"
        raise RuntimeError("the change failed on purpose")
    blocks["c"] = "3"
    assert list(journal.log("doc-1").keys) == ["b"]
    assert (counted.live, counted.wrong, counted.fired) == ({}, [], 1)
