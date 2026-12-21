# Decisions (slice #1667, design group-share-incremental §2.2, §6.1):
# - The pass line is what a read returns: only the changed blocks, the removed
#   keys, and one space-lock hold, whatever the length of the document.
# - The key names are recorded before the store commit.  A parked commit shows
#   that no reader sees them early, and a failed one that none is kept.
"""``read_blocks_since`` answers only what changed after the cursor."""

from __future__ import annotations

from dataclasses import replace
import threading
from typing import Any, Iterator

import pytest
from pycrdt import Map

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document import journal
from tests.daemon.orgfs.change_feed.support import create, group, update
from tests.daemon.orgfs.coordinator.support import OWNER, Cluster, clone_node, doc_id_of
from tests.daemon.orgfs.space_reads.support import ParkedNode, SpaceLockProbe, start

G1 = group("g1")


@pytest.fixture
def node() -> Iterator[ParkedNode]:
    made = ParkedNode(OWNER, "node-a")
    yield made
    made.stores.release.set()
    made.close()


@pytest.fixture
def space_id(node: ParkedNode) -> str:
    made = node.fs.create_space("team").space_id
    node.fs.mkdir(made, "conversations")
    return made


def _since(fs: Any, space_id: str, cursor: object | None, path: str = G1) -> Any:
    return fs.read_blocks_since(space_id, path, cursor)


@pytest.mark.parametrize("length", [10, 1000])
def test_one_new_block_costs_one_block_and_one_lock_hold(node: ParkedNode, space_id: str, length: int) -> None:
    blocks = {f"entry:{index:04}": "x" * 40 for index in range(length)}
    create(node.fs, space_id, G1, **blocks)
    first = _since(node.fs, space_id, None)
    assert first.full and dict(first.blocks) == blocks
    update(node.fs, space_id, G1, **blocks, new="y" * 40)
    probe = SpaceLockProbe(node.fs, space_id)
    read = _since(node.fs, space_id, first.cursor)
    assert (read.full, dict(read.blocks), read.removed) == (False, {"new": "y" * 40}, frozenset())
    assert sum(probe.holds.values()) == 1


def test_changed_removed_and_delete_only(node: ParkedNode, space_id: str) -> None:
    create(node.fs, space_id, G1, a="1", b="2", c="3")
    cursor = _since(node.fs, space_id, None).cursor
    same = _since(node.fs, space_id, cursor)
    assert (same.full, dict(same.blocks), same.removed, same.cursor) == (False, {}, frozenset(), cursor)
    update(node.fs, space_id, G1, a="1", b="changed", d="4")
    read = _since(node.fs, space_id, cursor)
    assert (read.full, dict(read.blocks), read.removed) == (False, {"b": "changed", "d": "4"}, {"c"})
    update(node.fs, space_id, G1, a="1", b="changed")
    only = _since(node.fs, space_id, read.cursor)
    assert (only.full, dict(only.blocks), only.removed) == (False, {}, {"d"})
    both = _since(node.fs, space_id, cursor)
    assert (both.full, dict(both.blocks), both.removed) == (False, {"b": "changed"}, {"c", "d"})
    update(node.fs, space_id, G1, a="1", b="changed", d="back")
    again = _since(node.fs, space_id, only.cursor)
    assert (dict(again.blocks), again.removed) == ({"d": "back"}, frozenset())


def test_a_cursor_of_another_document_or_an_unknown_one_gives_a_full_read(node: ParkedNode, space_id: str) -> None:
    create(node.fs, space_id, G1, a="1")
    create(node.fs, space_id, group("g2"), b="2")
    other = _since(node.fs, space_id, None, group("g2")).cursor
    for cursor in (other, object(), "text"):
        read = _since(node.fs, space_id, cursor)
        assert read.full and dict(read.blocks) == {"a": "1"}
    mine = _since(node.fs, space_id, None).cursor
    node.fs.move(space_id, G1, group("g3"))
    node.fs.move(space_id, group("g2"), G1)
    read = _since(node.fs, space_id, mine)
    assert read.full and dict(read.blocks) == {"b": "2"}
    assert not _since(node.fs, space_id, mine, group("g3")).full


def test_a_reader_waits_for_a_parked_commit_and_then_sees_it(node: ParkedNode, space_id: str) -> None:
    create(node.fs, space_id, G1, a="1")
    cursor = _since(node.fs, space_id, None).cursor
    node.stores.park()
    writer, _written = start(lambda: update(node.fs, space_id, G1, a="1", b="2"))
    assert node.stores.parked.wait(5.0)
    reader, seen = start(lambda: _since(node.fs, space_id, cursor))
    early = seen.finished.wait(0.2)
    node.stores.release.set()
    writer.join(5.0)
    reader.join(5.0)
    assert not early and seen.done
    assert (seen.value.full, dict(seen.value.blocks)) == (False, {"b": "2"})


def test_a_failed_commit_leaves_no_trace_and_gives_a_full_read(node: ParkedNode, space_id: str) -> None:
    create(node.fs, space_id, G1, a="1")
    cursor = _since(node.fs, space_id, None).cursor
    node.stores.park(fail=True)
    writer, written = start(lambda: update(node.fs, space_id, G1, a="1", b="2"))
    assert node.stores.parked.wait(5.0)
    reader, seen = start(lambda: _since(node.fs, space_id, cursor))
    node.stores.release.set()
    writer.join(5.0)
    reader.join(5.0)
    assert written.error is not None and seen.done
    assert seen.value.full and dict(seen.value.blocks) == {"a": "1"}
    update(node.fs, space_id, G1, a="1", c="3")
    read = _since(node.fs, space_id, seen.value.cursor)
    assert (read.full, dict(read.blocks)) == (False, {"c": "3"})


def test_an_old_cursor_past_the_limit_reads_all_and_a_recent_one_does_not(
    node: ParkedNode, space_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(journal, "KEYS_PER_DOCUMENT", 3)
    blocks = {"a": "1"}
    create(node.fs, space_id, G1, **blocks)
    cursors = [_since(node.fs, space_id, None).cursor]
    for index in range(5):
        blocks[f"k{index}"] = "v"
        update(node.fs, space_id, G1, **blocks)
        cursors.append(_since(node.fs, space_id, cursors[-1]).cursor)
    old, edge = _since(node.fs, space_id, cursors[1]), _since(node.fs, space_id, cursors[2])
    assert old.full and dict(old.blocks) == blocks
    assert not edge.full and set(edge.blocks) == {"k2", "k3", "k4"}
    update(node.fs, space_id, G1, **blocks, m1="v", m2="v", m3="v", m4="v")
    assert _since(node.fs, space_id, cursors[-1]).full


def test_the_least_recently_used_document_is_forgotten_first(
    node: ParkedNode, space_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(journal, "KEYS_PER_SPACE", 4)
    cursors = {}
    for name in ("g1", "g2", "g3"):
        create(node.fs, space_id, group(name), a="1")
        cursors[name] = _since(node.fs, space_id, None, group(name)).cursor
    for name in ("g1", "g2"):
        update(node.fs, space_id, group(name), a="1", b="2", c="3")
    _since(node.fs, space_id, cursors["g1"])
    update(node.fs, space_id, group("g3"), a="1", b="2")
    assert _since(node.fs, space_id, cursors["g2"], group("g2")).full
    assert not _since(node.fs, space_id, cursors["g1"]).full
    assert not _since(node.fs, space_id, cursors["g3"], group("g3")).full


def test_a_text_document_stays_a_text_document(node: ParkedNode, space_id: str) -> None:
    node.fs.write_text(space_id, G1, '{"a":"1"}')
    node.fs.write_text(space_id, group("plain"), "hello")
    first = _since(node.fs, space_id, None)
    assert first.full and dict(first.blocks) == {"a": "1"}
    assert _since(node.fs, space_id, first.cursor).full
    with pytest.raises(OrgFsError) as refused:
        _since(node.fs, space_id, None, group("plain"))
    assert refused.value.code == "invalid-argument"
    node.fs.write_text(space_id, G1, '{"a":"2"}')
    document = node.fs._registry(space_id).content(doc_id_of(node.fs, space_id, G1))
    assert not document.is_block_map


def test_an_emptied_document_reads_as_no_blocks(node: ParkedNode, space_id: str) -> None:
    create(node.fs, space_id, G1, a="1")
    cursor = _since(node.fs, space_id, None).cursor
    registry = node.fs._registry(space_id)
    document = registry.content(doc_id_of(node.fs, space_id, G1))
    with registry.journal.recording(doc_id_of(node.fs, space_id, G1), document.doc):
        del document.doc.get("blocks", type=Map)["a"]
    read, full = _since(node.fs, space_id, cursor), _since(node.fs, space_id, None)
    assert (read.full, dict(read.blocks), read.removed) == (False, {}, {"a"})
    assert (full.full, dict(full.blocks)) == (True, {})


def test_content_that_has_not_arrived_is_pending_and_keeps_the_cursor(node: ParkedNode, space_id: str) -> None:
    create(node.fs, space_id, G1, a="1")
    peer = clone_node(node, space_id, OWNER, "node-b")
    try:
        cluster = Cluster(space_id, [node, peer])
        cursor = _since(peer.fs, space_id, None).cursor
        update(node.fs, space_id, G1, a="1", b="2")
        doc_id = doc_id_of(node.fs, space_id, G1)
        for name in ("tree", doc_id):
            mine = cluster.host(peer)
            found = cluster.host(node).read_update(name, mine.read_vectors((name,))[name])
            assert found is not None
            mine.apply_remote(name, found[0], found[1], "node-a")
            read = _since(peer.fs, space_id, cursor)
            if name == "tree":
                assert read.pending and read.cursor == cursor and not read.blocks and not read.full
        assert (read.pending, read.full, dict(read.blocks)) == (False, False, {"b": "2"})
    finally:
        peer.close()


def test_an_overflow_forgets_each_document_once_and_leaves_the_quiet_ones(
    node: ParkedNode, space_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(journal, "KEYS_PER_SPACE", 4)
    quiet = [group(f"quiet{index}") for index in range(20)]
    for path in quiet:
        create(node.fs, space_id, path, a="1")
    logs = node.fs._registry(space_id).journal
    logs.clear()
    cursors = {path: _since(node.fs, space_id, None, path).cursor for path in quiet}
    forgotten: list[Any] = []
    forget = journal.KeyLog.forget

    def counted(log: Any) -> None:
        if log.keys or getattr(log, "sequence", 0):
            forgotten.append(log)
        forget(log)

    monkeypatch.setattr(journal.KeyLog, "forget", counted)
    for index in range(8):
        create(node.fs, space_id, group(f"busy{index}"), a="1")
        update(node.fs, space_id, group(f"busy{index}"), a="1", b="2", c="3")
        assert logs.size == sum(len(log.keys) for log in logs.logs.values()) <= 4
    assert len(forgotten) == len(set(map(id, forgotten))) == 6
    assert not any(_since(node.fs, space_id, cursors[path], path).full for path in quiet)


def test_the_read_takes_its_arguments_by_name(node: ParkedNode, space_id: str) -> None:
    create(node.fs, space_id, G1, a="1")
    first = node.fs.read_blocks_since(space_id=space_id, path=G1)
    probe = SpaceLockProbe(node.fs, space_id)
    update(node.fs, space_id, G1, a="2")
    probe.reset()
    read = node.fs.read_blocks_since(path=G1, cursor=first.cursor, space_id=space_id)
    assert (read.full, dict(read.blocks)) == (False, {"a": "2"})
    assert probe.count(threading.get_ident()) == 1


def test_a_cursor_ahead_of_the_log_is_not_known(node: ParkedNode, space_id: str) -> None:
    create(node.fs, space_id, G1, a="1")
    ahead = replace(_since(node.fs, space_id, None).cursor, sequence=100)
    update(node.fs, space_id, G1, a="2")
    read = _since(node.fs, space_id, ahead)
    assert read.full and dict(read.blocks) == {"a": "2"}
