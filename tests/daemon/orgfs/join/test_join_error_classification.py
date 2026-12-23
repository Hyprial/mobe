# Decisions (KP-216, candidate mechanism (b), 2026-12-07):
# - A join that lost its holder mid-page classifies the failure from the
#   holder's presence: "offline" is the retryable shape OrgNetworkService waits
#   for, anything else fails the org join at once.  The verdict must come from
#   the presence the join saw when its pull ended.  A later look at the same
#   supplier can already see it back, and a holder that returns between two
#   looks must not turn a retryable failure into a final one.
# - The recovery is injected at the narrowest seam the test support has: the
#   reader's presence predicate, the callable ``bind_transport`` stores on the
#   runtime, which the join reads through ``self._supplier_online``.  It is
#   wrapped so that the holder answers offline to the first read the join
#   makes after its pull ended and by the real predicate from the second read
#   on.  Nothing sleeps and nothing is timed: the read that ends the offline
#   answer is the join's own, so the return lands between the two looks
#   whenever the join takes two.
# - Only the join's thread consumes that state.  A join runs as an effect on
#   the lifecycle lane, and the sync's own worker reads the same callable from
#   its thread (``_run_scheduled_sync``); those reads get the real predicate
#   and are not counted.  The join's thread is the one that applied the pulled
#   documents, since ``apply_remote`` returns after the space's command loop
#   finished.
# - The pull itself is not cut.  The round ends normally and the loss is only
#   what the join observes afterwards, the state the KP-216 failure was
#   reported from: the join's own "supplier went offline" message.
# - Both levels are asserted.  The error: code "not-a-member" with reason
#   "supplier-not-online", read where ``OrgNetworkService`` reads it.  The
#   caller: ``_join_with_retry`` calls the injected sleep instead of raising.
# - The org service's join timeout is generous here on purpose.  A retryable
#   error raised after the deadline is re-raised unchanged, which is candidate
#   mechanism (a) of KP-216 and not what these cases measure; with a deadline
#   a loaded machine cannot use up, a failure names the classification alone.
# - The second case pins what the first one depends on: the join asks for the
#   holder's presence once on its own thread, raises the retryable error, and a
#   later join completes the space.
"""A holder that returns between two presence looks stays a retryable failure."""

from __future__ import annotations

from collections.abc import Callable, Iterator
import threading

import pytest

from mobe.core.domain.cells.kinds.org.network.directory import InvalidDeviceQuarantine
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkService
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError, SpaceInfo
from tests.daemon.orgfs.mesh.replication.state_support import StatePeers, open_state_peers
from tests.daemon.orgfs.runtime_state.support import Peer, eventually, text, tree

JOIN_TIMEOUT_SECONDS = 30.0
RETRYABLE = ("not-a-member", "supplier-not-online")


@pytest.fixture
def state_peers(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Iterator[StatePeers]:
    yield from open_state_peers(tmp_path, monkeypatch)


class _HolderLostAfterTheCatalog:
    """Owner, reader, and a holder that answers offline to the join's next presence read.

    ``answers`` is what the holder answered the join's own thread, in order.
    """

    def __init__(self, peers: StatePeers) -> None:
        self.reader: Peer = peers.add("node-reader", "user:reader")
        self.owner: Peer = peers.add("node-owner", "user:owner")
        self.holder = self.owner.node_id
        space: SpaceInfo = self.owner.fs.create_space("holder lost after the catalog")
        self.owner.fs.invite(space.space_id, "user:reader", "rw")
        for index in range(3):
            self.owner.fs.write_text(space.space_id, f"file-{index}.txt", f"body-{index}")
        self.owner.sync(space.space_id)
        self.space = space
        self.answers: list[bool] = []
        self.errors: list[tuple[str, object]] = []
        self.joining_thread: threading.Thread | None = None
        self._offline_reads_left = 0
        self._lost_once = False
        runtime = self.reader.runtime
        assert runtime is not None
        self._presence: Callable[[str], bool] = runtime._supplier_online
        runtime._supplier_online = self._presence_seen_by_the_join
        self._join = runtime.join
        runtime.join = self._join_recording_errors
        apply_remote = self.reader.fs.apply_remote

        def apply_on_the_joining_thread(space_id, doc_id, update, vector, peer):
            self.joining_thread = threading.current_thread()
            return apply_remote(space_id, doc_id, update, vector, peer)

        self.reader.fs.apply_remote = apply_on_the_joining_thread

    def _presence_seen_by_the_join(self, supplier: str) -> bool:
        online = self._presence(supplier)
        if supplier != self.holder or threading.current_thread() is not self.joining_thread:
            return online
        if self._offline_reads_left:
            self._offline_reads_left -= 1
            online = False
        self.answers.append(online)
        return online

    def _join_recording_errors(self, space_id: str, *, timeout: float | None = None) -> SpaceInfo:
        try:
            return self._join(space_id) if timeout is None else self._join(space_id, timeout=timeout)
        except OrgFsError as error:
            self.errors.append((error.code, error.details.get("reason")))
            raise

    def lose_the_holder(self) -> None:
        """The first pull has ended: the holder answers offline to the join's next read.

        Only the first join loses the holder; a later join pulls from it online.
        """

        if self._lost_once:
            return
        self._lost_once = True
        self._offline_reads_left = 1
        self.answers.clear()


def _assert_not_joined(reader: Peer, space_id: str) -> None:
    assert reader.fs.spaces() == ()
    with pytest.raises(OrgFsError) as error:
        reader.fs.stat(space_id, "id:root")
    assert error.value.code == "unknown-space"
    assert not (reader.spaces_root / space_id).exists()


def _assert_complete(pair: _HolderLostAfterTheCatalog) -> None:
    space_id = pair.space.space_id
    reader, owner = pair.reader, pair.owner
    assert reader.fs.spaces() == (pair.space,)
    assert reader.fs.space_meta(space_id) == owner.fs.space_meta(space_id)
    assert reader.fs.members(space_id) == owner.fs.members(space_id)
    assert tree(reader.fs, space_id) == tree(owner.fs, space_id)
    for index in range(3):
        eventually(lambda index=index: text(reader.fs, space_id, f"file-{index}.txt") == f"body-{index}")


def _lose_after_the_catalog(pair: _HolderLostAfterTheCatalog) -> None:
    """Lose the holder once the reader has applied the tree document."""

    apply_remote = pair.reader.fs.apply_remote

    def apply_then_lose(space_id, doc_id, update, vector, peer):
        outcome = apply_remote(space_id, doc_id, update, vector, peer)
        if doc_id == "tree":
            pair.lose_the_holder()
        return outcome

    pair.reader.fs.apply_remote = apply_then_lose


def test_a_holder_that_returns_between_two_presence_looks_stays_retryable(
    state_peers: StatePeers, tmp_path
) -> None:
    pair = _HolderLostAfterTheCatalog(state_peers)
    _lose_after_the_catalog(pair)
    sleeps: list[float] = []

    def holder_is_back(seconds: float) -> None:
        sleeps.append(seconds)
        _assert_not_joined(pair.reader, pair.space.space_id)

    service = OrgNetworkService(
        fs=pair.reader.fs, home=tmp_path / "reader-home", node_id="node-reader",
        owner="reader", invalid_devices=InvalidDeviceQuarantine(),
        sleep=holder_is_back, join_timeout_seconds=JOIN_TIMEOUT_SECONDS,
    )

    service._join_with_retry(pair.space.space_id)  # noqa: SLF001 - the org join's retry loop

    assert pair.errors == [RETRYABLE]
    assert sleeps, "the org join must wait for the holder, not fail on its return"
    _assert_complete(pair)


def test_a_join_reads_the_lost_holder_once_and_raises_the_retryable_error(
    state_peers: StatePeers
) -> None:
    pair = _HolderLostAfterTheCatalog(state_peers)
    _lose_after_the_catalog(pair)

    with pytest.raises(OrgFsError) as error:
        pair.reader.fs.join(pair.space.space_id)

    assert (error.value.code, error.value.details.get("reason")) == RETRYABLE
    assert pair.answers == [False]
    _assert_not_joined(pair.reader, pair.space.space_id)
    assert pair.reader.fs.join(pair.space.space_id) == pair.space
    _assert_complete(pair)
