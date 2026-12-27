"""The ledger and projection fence used by reclamation, independent of lifecycle hooks."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from threading import Event
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.storage import blob_authority, blobs
from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime
from tests.daemon.orgfs.known_spaces.support import inventory, ledger_file, seed_inventory, writer
from tests.daemon.orgfs.runtime_state.support import pending_reclaims, reclaim_until


def candidate(node):
    sid = node.facade.create_space("cleanup").space_id
    digest = node.blobs.put(sid, b"unused bytes", reason="test")
    node.blobs.queue_reclaims(sid, (digest,))
    return sid, digest


def guard(node, *, complete=True):
    """Install a fresh inventory after the startup registration has left the storage lane."""
    node.blobs.references()
    inventory = blob_authority.KnownSpaceInventory()
    inventory.complete = complete
    node._known_spaces = inventory
    return inventory


@pytest.mark.parametrize("condition", ["unscanned", "pending", "missing-space", "missing-table", "unreadable", "busy"])
def test_reclaim_waits_for_inventory_and_preserves_the_queue(tmp_path, runtime, condition):
    home = tmp_path / "home"
    node = runtime(home)
    sid, digest = candidate(node)
    absent = str(uuid4())
    if condition in {"missing-table", "unreadable"}:
        with closing(sqlite3.connect(ledger_file(home))) as db, db:
            db.execute("DROP TABLE IF EXISTS known_spaces")
            if condition == "unreadable":
                db.execute("CREATE TABLE known_spaces (wrongColumn TEXT)")
    else:
        seed_inventory(home, sid, *([absent] if condition == "missing-space" else []))
    state = guard(node, complete=condition != "unscanned")
    if condition == "pending":
        state.pending.add(absent)
    expected = {
        "unscanned": "space-inventory-incomplete", "pending": "space-registration-pending",
    }.get(condition, "space-inventory-unavailable")
    reasons = []
    with writer(home, condition == "busy"):
        reclaim_until(node, lambda: expected in reasons, reasons=reasons)
        assert node.blobs.contains(digest)
        assert pending_reclaims(node.blobs) == (digest,)
    with closing(sqlite3.connect(ledger_file(home))) as db, db:
        db.execute("DROP TABLE IF EXISTS known_spaces")
    seed_inventory(home, sid)
    state.complete = True
    state.pending.clear()
    reclaim_until(node, lambda: not node.blobs.contains(digest))
    assert pending_reclaims(node.blobs) == ()


def test_a_discard_directory_defers_reclaim_until_it_is_removed(tmp_path, runtime):
    home = tmp_path / "home"
    node = runtime(home)
    sid, digest = candidate(node)
    seed_inventory(home, sid)
    guard(node)
    marker = home / "orgfs" / "spaces" / f".discard-{uuid4()}"
    marker.mkdir()
    reasons = []
    reclaim_until(node, lambda: "discard-in-progress" in reasons, reasons=reasons)
    assert node.blobs.contains(digest)
    assert pending_reclaims(node.blobs) == (digest,)
    marker.rmdir()
    reclaim_until(node, lambda: not node.blobs.contains(digest))


def test_retirement_invalidates_the_old_receipt_before_same_id_republication(tmp_path, runtime):
    home = tmp_path / "home"
    node = runtime(home)
    state = guard(node)
    sid = str(uuid4())
    seed_inventory(home)
    state.pending.add(sid)
    state.flush(node.blobs)
    assert state._write is not None
    assert node.blobs.reclaim_finished(state._write[1], 5)
    state.retire(sid)
    assert state.pending == set()
    assert inventory(home) == {sid}
    with closing(sqlite3.connect(ledger_file(home))) as db, db:
        db.execute("DELETE FROM known_spaces WHERE spaceId = ?", (sid,))
    state.pending.add(sid)
    state.flush(node.blobs)
    assert state.pending == {sid}
    reclaim_until(node, lambda: not state.pending, attempt=lambda: state.flush(node.blobs))
    assert inventory(home) == {sid}


def test_registration_is_published_to_the_lane_before_storage_retirement(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    node = runtime(home)
    state = guard(node)
    sid = str(uuid4())
    state.pending.add(sid)
    cell = node.blobs._cell
    before_submit, submit = Event(), Event()
    submission_order = []

    def pause_flush(command):
        operation = getattr(command, "operation", None)
        if isinstance(operation, blob_authority._RegisterKnownSpaces) and not submission_order:
            before_submit.set()
            assert submit.wait(5)
        result = cell.tell(command)
        if isinstance(operation, blob_authority._RegisterKnownSpaces):
            submission_order.append(("register", operation.space_ids))
        elif isinstance(operation, blob_authority._QueueReclaims) and operation.retire:
            submission_order.append(("retire", operation.space_id))
        return result

    def publish():
        with node.facade._lock:
            state.flush(node.blobs)

    before_retire = Event()

    def retire():
        before_retire.set()
        node._retire_known_space(sid)

    class PausedCell:
        tell = staticmethod(pause_flush)

        def __getattr__(self, name):
            return getattr(cell, name)

    monkeypatch.setattr(node.blobs, "_cell", PausedCell())
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            flushing = pool.submit(publish)
            assert before_submit.wait(5)
            retiring = pool.submit(retire)
            assert before_retire.wait(5)
            with pytest.raises(TimeoutError):
                retiring.result(timeout=0.2)
        finally:
            submit.set()
        flushing.result(timeout=5)
        retiring.result(timeout=5)
    assert submission_order == [("register", frozenset({sid})), ("retire", sid)]
    assert sid not in state.pending and sid not in state._write[0]
    reclaim_until(node, lambda: state._write is None, attempt=lambda: state.flush(node.blobs))
    assert sid not in inventory(home)


def test_slow_inventory_read_still_processes_one_candidate(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    node = runtime(home)
    sid, first = candidate(node)
    digests = (first, *(node.blobs.put(sid, body, reason="test") for body in (b"second", b"third")))
    node.blobs.queue_reclaims(sid, digests[1:])
    seed_inventory(home, sid)
    guard(node)
    elapsed = False
    reads = 0

    def slow_read(db, opened):
        nonlocal elapsed, reads
        elapsed = True
        reads += 1
        assert inventory(home) == {sid}
        return True

    clock = SimpleNamespace(**{**vars(time), "monotonic": lambda: float("inf") if elapsed else 0.0})
    monkeypatch.setattr(blobs, "known_spaces_are_open", slow_read)
    monkeypatch.setattr(blobs, "time", clock)
    reclaim_until(node, lambda: not any(node.blobs.contains(digest) for digest in digests))
    assert reads >= len(digests)
    assert pending_reclaims(node.blobs) == ()


def test_registration_keeps_a_busy_first_write_pending_and_never_forgets_an_absent_id(tmp_path, runtime):
    home = tmp_path / "home"
    node = runtime(home)
    state = guard(node)
    absent = str(uuid4())
    with closing(sqlite3.connect(ledger_file(home))) as db, db:
        db.execute("DROP TABLE IF EXISTS known_spaces")
    state.pending.add(absent)
    with writer(home):
        state.flush(node.blobs)
        assert state._write is not None
        receipt = state._write[1]
        assert receipt.done.wait(5)
        assert receipt.error is not None
        state.flush(node.blobs)
        assert state.pending == {absent}
        with closing(sqlite3.connect(ledger_file(home))) as db:
            assert db.execute("SELECT name FROM sqlite_master WHERE name = 'known_spaces'").fetchone() is None
    reclaim_until(node, lambda: not state.pending, attempt=lambda: state.flush(node.blobs))
    assert inventory(home) == {absent}


def test_registration_while_a_write_is_in_flight_does_not_replace_its_receipt(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    node = runtime(home)
    state = guard(node)
    sid = str(uuid4())
    receipt = blob_authority._Waiter(Event())
    state._write = frozenset(), receipt
    state.pending.add(sid)
    calls = 0

    def another_write(operation):
        nonlocal calls
        calls += 1
        return blob_authority._Waiter(Event())

    monkeypatch.setattr(node.blobs, "_call", another_write)
    state.flush(node.blobs)
    assert state.pending == {sid}
    assert state._write == (frozenset(), receipt)
    assert calls == 0


def test_retiring_an_id_does_not_write_it_to_an_idle_ledger(tmp_path, runtime):
    home = tmp_path / "home"
    node = runtime(home)
    state = guard(node)
    absent = str(uuid4())
    state.pending.add(absent)
    state.flush(node.blobs, retiring=frozenset({absent}))
    assert state._write is not None
    assert state._write[0] == frozenset()
    assert node.blobs.reclaim_finished(state._write[1], 5)
    state.flush(node.blobs, retiring=frozenset({absent}))
    assert inventory(home) == set()
    assert state.pending == {absent}
    state.flush(node.blobs)
    reclaim_until(node, lambda: not state.pending, attempt=lambda: state.flush(node.blobs))
    assert inventory(home) == {absent}


def test_inventory_and_reference_reads_share_the_unlink_transaction(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    node = runtime(home)
    sid, digest = candidate(node)
    pinned = node.blobs.put(sid, b"still pinned", reason="test")
    node.blobs.queue_reclaims(None, (pinned,))
    seed_inventory(home, sid)
    guard(node)
    path = node.blobs._path(digest)
    unlink = type(path).unlink
    connection = node.blobs._store._db
    statements = []
    unlinked = []

    def check_transaction(item, *args, **kwargs):
        if item == path:
            assert connection.in_transaction
            start = max(i for i, statement in enumerate(statements) if statement == "BEGIN IMMEDIATE")
            reads = statements[start:]
            assert "COMMIT" not in reads
            assert "SELECT spaceId FROM known_spaces" in reads
            assert any(statement.startswith("SELECT 1 FROM blob_refs") for statement in reads)
            with closing(sqlite3.connect(ledger_file(home), timeout=0)) as other:
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    other.execute("BEGIN IMMEDIATE")
            unlinked.append(item)
        return unlink(item, *args, **kwargs)

    connection.set_trace_callback(statements.append)
    monkeypatch.setattr(type(path), "unlink", check_transaction)
    try:
        reclaim_until(node, lambda: node.blobs.pending_reclaim_count() == 0)
    finally:
        connection.set_trace_callback(None)
    assert unlinked == [path]
    assert node.blobs.contains(pinned)


def test_a_registration_reads_the_marks_under_their_lock(tmp_path, runtime):
    """This proves only that the lock is taken, not that a copy without it fails."""
    node = runtime(tmp_path / "home")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with node._resource_lock:
            registering = pool.submit(node._register_spaces)
            with pytest.raises(TimeoutError):
                registering.result(timeout=0.5)
        registering.result(timeout=5)
