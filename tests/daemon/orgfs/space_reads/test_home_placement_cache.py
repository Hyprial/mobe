# Decisions (slice #1547, design §B.5 item 1 "G0", §B.7 row "G0 归属缓存不过期"):
# - ``CellSpaces`` runs over a counting stand-in of the facade, as
#   tests/daemon/composition/cells/test_cell_spaces.py does, and also counts
#   ``members``.  A cache hit must make neither call and must not take the
#   home space's lock on the calling thread: a cache that asked another locked
#   facade method for the meta version would still queue at the read
#   authority lock.
# - A tagged home's kind is immutable and it admits only its owner, locally
#   (``invite``, ``update_space_meta``) and remotely (admission
#   ``owner-home-membership``).  Routing therefore changes through an untagged
#   ``mobe-home``: its member table decides whether ``private_space`` adopts it,
#   and its tag (set here or on another device) makes it a home.  Each
#   invalidation test primes the cache first, then changes the member table or
#   the tag locally or through ``SyncHost.apply_remote`` from a second device of
#   the same owner.  They pass before the cache exists and guard it once it does.
# - Design revision 9e9e1f1c9b: a miss reads kind, owner, members and a
#   revision in ONE space-actor read (one outermost space-lock hold, no
#   ``space_meta``/``members`` calls).  The interleaving test commits the tag
#   right after the caller's first release of the space lock, i.e. between what
#   used to be the two reads; a cache that took its revision after the data
#   would keep the pre-tag answer and miss the home.
# - The tests sit under orgfs/ because the slice owns these test dirs; the
#   placement under test is the app composition's ``CellSpaces``.
"""Owner-home placement is cached per meta version and never routes stale."""

from __future__ import annotations

import threading
from typing import Any

from mobe.core.app.composition.cells.spaces import OWNER_HOME_KIND, OWNER_HOME_NAME, CellSpaces
from mobe.core.domain.cells.model import CellScope

from tests.daemon.orgfs.coordinator.support import OWNER, Cluster, Node, clone_node

from .support import SpaceLockProbe

BOB = "user:bob"


class _Counting:
    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.meta_reads = 0
        self.member_reads = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def space_meta(self, space_id: str) -> Any:
        self.meta_reads += 1
        return self._inner.space_meta(space_id)

    def members(self, space_id: str) -> Any:
        self.member_reads += 1
        return self._inner.members(space_id)

    def reset(self) -> None:
        self.meta_reads = 0
        self.member_reads = 0


def _home_ids(spaces: CellSpaces) -> list[str]:
    return [ref.space_id for ref in spaces.home_spaces(OWNER)]


def _write_target(spaces: CellSpaces) -> str:
    (target,) = spaces.write_spaces(CellScope("owner"), OWNER)
    return target.space_id


def test_a_cache_hit_reads_neither_meta_nor_members_nor_takes_the_space_lock() -> None:
    node = Node(OWNER, "node-a")
    try:
        fs = _Counting(node.fs)
        spaces = CellSpaces(fs)
        home = spaces.private_space(OWNER)
        assert home is not None
        probe = SpaceLockProbe(node.fs, home.space_id)
        assert _home_ids(spaces) == [home.space_id]
        fs.reset()
        probe.reset()

        for _ in range(3):
            assert _home_ids(spaces) == [home.space_id]
            assert _write_target(spaces) == home.space_id

        assert (fs.meta_reads, fs.member_reads) == (0, 0)
        assert probe.count(threading.get_ident()) == 0, probe.holds
    finally:
        node.close()


def test_a_local_member_removal_lets_the_next_write_adopt_the_untagged_home() -> None:
    node = Node(OWNER, "node-a")
    try:
        orphan = node.fs.create_space(OWNER_HOME_NAME).space_id
        node.fs.invite(orphan, BOB, "rw")
        spaces = CellSpaces(_Counting(node.fs))
        assert _home_ids(spaces) == []

        node.fs.remove_member(orphan, BOB)

        assert _write_target(spaces) == orphan
        assert node.fs.space_meta(orphan)["kind"] == OWNER_HOME_KIND
    finally:
        node.close()


def test_a_local_invite_keeps_the_next_write_off_the_shared_space() -> None:
    node = Node(OWNER, "node-a")
    try:
        orphan = node.fs.create_space(OWNER_HOME_NAME).space_id
        spaces = CellSpaces(_Counting(node.fs))
        assert _home_ids(spaces) == []

        node.fs.invite(orphan, BOB, "rw")

        target = _write_target(spaces)
        assert target != orphan
        assert {row.user for row in node.fs.members(target)} == {OWNER}
        assert node.fs.space_meta(orphan).get("kind") is None
    finally:
        node.close()


def test_a_local_tag_makes_the_space_a_home_on_the_next_read() -> None:
    node = Node(OWNER, "node-a")
    try:
        space_id = node.fs.create_space(OWNER_HOME_NAME).space_id
        spaces = CellSpaces(_Counting(node.fs))
        assert _home_ids(spaces) == []

        node.fs.update_space_meta(space_id, {"kind": OWNER_HOME_KIND})

        assert _home_ids(spaces) == [space_id]
    finally:
        node.close()


def test_a_remote_tag_and_member_change_reach_the_peer_placement() -> None:
    origin = Node(OWNER, "node-a")
    peer: Node | None = None
    try:
        shared = origin.fs.create_space(OWNER_HOME_NAME).space_id
        origin.fs.invite(shared, BOB, "rw")
        peer = clone_node(origin, shared, OWNER, "node-b")
        cluster = Cluster(shared, [origin, peer])
        spaces = CellSpaces(_Counting(peer.fs))
        assert _home_ids(spaces) == []

        origin.fs.remove_member(shared, BOB)
        origin.fs.update_space_meta(shared, {"kind": OWNER_HOME_KIND})
        assert cluster.deliver() > 0
        assert {row.user for row in peer.fs.members(shared)} == {OWNER}

        assert _home_ids(spaces) == [shared]
        assert _write_target(spaces) == shared
    finally:
        origin.close()
        if peer is not None:
            peer.close()


def test_a_remote_member_change_alone_reaches_the_peer_adoption() -> None:
    origin = Node(OWNER, "node-a")
    peer: Node | None = None
    try:
        orphan = origin.fs.create_space(OWNER_HOME_NAME).space_id
        origin.fs.invite(orphan, BOB, "rw")
        peer = clone_node(origin, orphan, OWNER, "node-b")
        cluster = Cluster(orphan, [origin, peer])
        spaces = CellSpaces(_Counting(peer.fs))
        assert _home_ids(spaces) == []

        origin.fs.remove_member(orphan, BOB)
        assert cluster.deliver() > 0

        assert _write_target(spaces) == orphan
    finally:
        origin.close()
        if peer is not None:
            peer.close()


def test_a_cache_miss_reads_one_space_in_one_space_lock_hold() -> None:
    node = Node(OWNER, "node-a")
    try:
        fs = _Counting(node.fs)
        spaces = CellSpaces(fs)
        assert _home_ids(spaces) == []
        orphan = node.fs.create_space(OWNER_HOME_NAME).space_id
        probe = SpaceLockProbe(node.fs, orphan)
        fs.reset()
        probe.reset()

        assert _home_ids(spaces) == []

        assert (fs.meta_reads, fs.member_reads) == (0, 0)
        assert probe.count(threading.get_ident()) == 1, probe.holds
    finally:
        node.close()


def test_a_tag_committed_between_placement_reads_is_seen_by_the_next_read() -> None:
    node = Node(OWNER, "node-a")
    try:
        space_id = node.fs.create_space(OWNER_HOME_NAME).space_id
        spaces = CellSpaces(_Counting(node.fs))
        probe = SpaceLockProbe(node.fs, space_id)
        landed: list[object] = []

        def tag_on_another_thread() -> None:
            worker = threading.Thread(
                target=lambda: landed.append(node.fs.update_space_meta(space_id, {"kind": OWNER_HOME_KIND}))
            )
            worker.start()
            worker.join(5.0)

        probe.after_release(threading.get_ident(), tag_on_another_thread)
        spaces.home_spaces(OWNER)
        assert landed, "the interleaved tag commit did not land"

        assert _home_ids(spaces) == [space_id]
        assert _write_target(spaces) == space_id
    finally:
        node.close()
