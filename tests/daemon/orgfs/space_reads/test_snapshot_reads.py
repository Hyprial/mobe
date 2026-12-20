# Decisions (slice #1547, design §B.5 item 3 "G2", §B.7 row "G2 快照一致"):
# - A commit is parked inside ``StateStore.commit`` (``ParkingStores``): the
#   lane worker holds the space lock and the Doc already carries the new text.
#   ``read_text_snapshot``, ``stat`` and committed ``read_text`` must answer
#   from the last published snapshot without the space lock (zero outermost
#   holds on the reader thread) and must see the previous committed state.
# - A parked commit that fails leaves readers on the previous state.
# - A remote update is a commit too: once ``apply_remote`` returns, the peer
#   answers it lock-free, and while the peer's remote commit is parked the
#   peer still answers the previous update.
# - Parity guards pin what the snapshot must keep returning: the node row, a
#   content revision that moves with every commit, recorded authors, and the
#   facade's error for a missing path.  They pass before the snapshot exists.
"""Committed text reads answer from a published snapshot, not the space lock."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError

from tests.daemon.orgfs.coordinator.support import OWNER, Cluster, Node

from .support import ParkedNode, SpaceLockProbe, bounded, clone_parked, start

ALICE = "user:alice"
PATH = "notes.txt"


def _observe(fs: Any, space_id: str) -> tuple[Any, Any, tuple[str, str]]:
    return fs.read_text_snapshot(space_id, PATH), fs.stat(space_id, PATH), fs.read_text(space_id, PATH)


def _assert_consistent(observed: tuple[Any, Any, tuple[str, str]], content: str, version: str) -> None:
    snapshot, info, (text, text_version) = observed
    assert (snapshot.content, snapshot.version) == (content, version)
    assert info.version == version
    assert (text, text_version) == (content, version)
    assert snapshot.node == info


def test_reads_during_a_parked_commit_answer_the_previous_commit_without_the_lock() -> None:
    node = ParkedNode(OWNER, "node-a")
    try:
        space_id = node.fs.create_space("team").space_id
        first = node.fs.write_text(space_id, PATH, "v1")
        probe = SpaceLockProbe(node.fs, space_id)
        node.stores.park()
        writer, written = start(lambda: node.fs.write_text(space_id, PATH, "v2"))
        try:
            assert node.stores.parked.wait(5.0), "the second write never reached the store"
            probe.reset()
            reader = bounded(lambda: _observe(node.fs, space_id))
            answered = reader.done
        finally:
            node.stores.release.set()
        writer.join(5.0)

        assert answered, "a committed read queued behind the parked commit"
        assert reader.ident is not None and probe.count(reader.ident) == 0, probe.holds
        _assert_consistent(reader.value, "v1", first.version)
        assert written.done and written.error is None
        _assert_consistent(_observe(node.fs, space_id), "v2", written.value.version)
        assert written.value.version != first.version
    finally:
        node.stores.release.set()
        node.close()


def test_a_failed_parked_commit_leaves_readers_on_the_previous_commit() -> None:
    node = ParkedNode(OWNER, "node-a")
    try:
        space_id = node.fs.create_space("team").space_id
        first = node.fs.write_text(space_id, PATH, "v1")
        node.stores.park(fail=True)
        writer, written = start(lambda: node.fs.write_text(space_id, PATH, "v2"))
        try:
            assert node.stores.parked.wait(5.0)
            reader = bounded(lambda: _observe(node.fs, space_id))
            answered = reader.done
        finally:
            node.stores.release.set()
        writer.join(5.0)

        assert answered, "a committed read queued behind the parked commit"
        _assert_consistent(reader.value, "v1", first.version)
        assert isinstance(written.error, OrgFsError)
        _assert_consistent(_observe(node.fs, space_id), "v1", first.version)
    finally:
        node.stores.release.set()
        node.close()


def test_reads_after_a_commit_take_no_space_lock() -> None:
    node = Node(OWNER, "node-a")
    try:
        space_id = node.fs.create_space("team").space_id
        written = node.fs.write_text(space_id, PATH, "hello")
        probe = SpaceLockProbe(node.fs, space_id)
        probe.reset()

        observed = _observe(node.fs, space_id)

        assert probe.count(threading.get_ident()) == 0, probe.holds
        _assert_consistent(observed, "hello", written.version)
    finally:
        node.close()


def test_a_remote_update_is_read_lock_free_and_a_parked_one_stays_invisible() -> None:
    owner = Node(OWNER, "node-owner")
    alice: ParkedNode | None = None
    try:
        space_id = owner.fs.create_space("team").space_id
        owner.fs.invite(space_id, ALICE, "rw")
        parked = clone_parked(owner, space_id, ALICE, "node-alice")
        alice = parked
        cluster = Cluster(space_id, [owner, parked])
        second = owner.fs.write_text(space_id, PATH, "v2")
        assert cluster.deliver() > 0
        probe = SpaceLockProbe(parked.fs, space_id)
        probe.reset()
        _assert_consistent(_observe(parked.fs, space_id), "v2", second.version)
        assert probe.count(threading.get_ident()) == 0, probe.holds

        third = owner.fs.write_text(space_id, PATH, "v3")
        parked.stores.park()
        delivery, delivered = start(cluster.deliver)
        try:
            assert parked.stores.parked.wait(5.0), "the remote update never reached the peer store"
            reader = bounded(lambda: _observe(parked.fs, space_id))
            answered = reader.done
        finally:
            parked.stores.release.set()
        delivery.join(5.0)

        assert answered, "a committed read queued behind the parked remote commit"
        _assert_consistent(reader.value, "v2", second.version)
        assert delivered.error is None
        _assert_consistent(_observe(parked.fs, space_id), "v3", third.version)
    finally:
        owner.close()
        if alice is not None:
            alice.stores.release.set()
            alice.close()


def test_the_snapshot_keeps_revision_and_recorded_authors() -> None:
    node = Node(OWNER, "node-a")
    try:
        space_id = node.fs.create_space("team").space_id
        node.fs.write_text(space_id, PATH, "one")
        before = node.fs.read_text_snapshot(space_id, PATH, include_recorded_authors=True)
        node.fs.write_text(space_id, PATH, "two")
        after = node.fs.read_text_snapshot(space_id, PATH, include_recorded_authors=True)

        assert before.content_revision and after.content_revision
        assert before.content_revision != after.content_revision
        assert after.recorded_authors == node.fs.document_authors(space_id, PATH)
        assert OWNER in after.recorded_authors
        assert node.fs.read_text_snapshot(space_id, PATH).recorded_authors == ()
    finally:
        node.close()


def test_a_missing_path_fails_like_stat() -> None:
    node = Node(OWNER, "node-a")
    try:
        space_id = node.fs.create_space("team").space_id
        node.fs.write_text(space_id, PATH, "x")
        with pytest.raises(OrgFsError) as by_stat:
            node.fs.stat(space_id, "missing.txt")
        with pytest.raises(OrgFsError) as by_snapshot:
            node.fs.read_text_snapshot(space_id, "missing.txt")
        with pytest.raises(OrgFsError) as by_read:
            node.fs.read_text(space_id, "missing.txt")
        assert by_snapshot.value.code == by_read.value.code == by_stat.value.code
    finally:
        node.close()
