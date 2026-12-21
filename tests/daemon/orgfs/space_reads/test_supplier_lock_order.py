# Decisions (slice #1547, KP-220 read side, lead ruling 2026-12-21):
# - KP-220's captured cycle: a directory read in ``facade.read_text`` held the
#   space lock and waited on the sync's supplier lock, while the sync thread
#   held the supplier lock and waited on the space lock.  G2 must not move that
#   edge: a read that consults the sync (``observations`` for holder hints,
#   ``request_content`` for pending content) must not hold the space lock.
# - ``_SupplierSync`` stands in for the space sync with one supplier lock;
#   every entry records whether the calling thread held the space lock.  The
#   peer gets the tree row of one file without its content (pending) and the
#   full state of another (committed).
# - The stress pair runs a reader against a thread that takes the supplier
#   lock and then the space lock, with a 10 µs switch interval as in the
#   KP-220 repro.  Every lock wait is bounded, so a would-be deadlock shows as
#   a recorded timeout and the run still ends.
"""Reads never wait on the sync's supplier lock while holding the space lock."""

from __future__ import annotations

import sys
import threading
from typing import Any

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError

from tests.daemon.orgfs.coordinator.support import OWNER, Node, RecordingSync, clone_node

from .support import SpaceLockProbe, start

ALICE = "user:alice"
COMMITTED = "done.txt"
PENDING = "pending.txt"


class _SupplierSync:
    def __init__(self, probe: SpaceLockProbe) -> None:
        self.supplier = threading.Lock()
        self.probe = probe
        self.calls: list[tuple[str, bool]] = []
        self.timeouts = 0

    def _enter(self, name: str) -> None:
        self.calls.append((name, self.probe.held_here()))
        if not self.supplier.acquire(timeout=1.0):
            self.timeouts += 1
            return
        self.supplier.release()

    def publish(self, doc_id: str, update: bytes, vector: bytes) -> None:
        return None

    def observations(self) -> tuple[Any, ...]:
        self._enter("observations")
        return ()

    def request_content(self, doc_id: str) -> None:
        self._enter("request_content")


def _peer_with_pending_file() -> tuple[Node, Node, str, _SupplierSync, SpaceLockProbe]:
    owner = Node(OWNER, "node-owner")
    space_id = owner.fs.create_space("team").space_id
    owner.fs.invite(space_id, ALICE, "rw")
    owner.fs.write_text(space_id, COMMITTED, "kept")
    alice = clone_node(owner, space_id, ALICE, "node-alice")
    recording = RecordingSync()
    owner.fs.attach_sync(space_id, recording)
    owner.fs.write_text(space_id, PENDING, "not here yet")
    assert owner.fs.drain_broadcasts((space_id,), timeout=5.0)
    host = alice.fs.sync_host(space_id)
    for doc_id, update, vector in list(recording.published):
        if doc_id in ("meta", "tree"):
            host.apply_remote(doc_id, update, vector, owner.node_id)
    probe = SpaceLockProbe(alice.fs, space_id)
    sync = _SupplierSync(probe)
    alice.fs.attach_sync(space_id, sync)
    return owner, alice, space_id, sync, probe


def test_a_pending_read_consults_the_sync_without_the_space_lock() -> None:
    owner, alice, space_id, sync, _probe = _peer_with_pending_file()
    try:
        with pytest.raises(OrgFsError) as raised:
            alice.fs.read_text(space_id, PENDING)
        assert raised.value.code == "content-pending"
        with pytest.raises(OrgFsError):
            alice.fs.read_text_snapshot(space_id, PENDING)

        assert sync.calls, "the pending read never asked the sync for holders"
        assert [call for call in sync.calls if call[1]] == [], sync.calls
    finally:
        owner.close()
        alice.close()


def test_a_committed_read_never_holds_the_space_lock_into_the_sync() -> None:
    owner, alice, space_id, sync, _probe = _peer_with_pending_file()
    try:
        for _ in range(3):
            assert alice.fs.read_text(space_id, COMMITTED)[0] == "kept"
            assert alice.fs.read_text_snapshot(space_id, COMMITTED).content == "kept"
            alice.fs.stat(space_id, COMMITTED)

        assert [call for call in sync.calls if call[1]] == [], sync.calls
    finally:
        owner.close()
        alice.close()


def test_reads_and_a_supplier_then_space_locker_never_wait_on_each_other() -> None:
    owner, alice, space_id, sync, probe = _peer_with_pending_file()
    previous = sys.getswitchinterval()
    stuck: list[str] = []
    stop = threading.Event()

    def supplier_side() -> None:
        while not stop.is_set():
            with sync.supplier:
                if not probe.lock.acquire(timeout=1.0):
                    stuck.append("supplier-side waited on the space lock")
                    continue
                probe.lock.release()

    def reader_side() -> None:
        for _ in range(100):
            for path in (COMMITTED, PENDING):
                try:
                    alice.fs.read_text(space_id, path)
                except OrgFsError:
                    pass

    try:
        sys.setswitchinterval(1e-5)
        supplier, _ = start(supplier_side)
        reader, read = start(reader_side)
        reader.join(30.0)
        stop.set()
        supplier.join(5.0)
    finally:
        stop.set()
        sys.setswitchinterval(previous)
        owner.close()
        alice.close()

    assert read.done, read.error
    assert stuck == [] and sync.timeouts == 0, (stuck, sync.timeouts)
