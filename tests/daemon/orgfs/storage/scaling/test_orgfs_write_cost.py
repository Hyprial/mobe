# Decisions (phase D, package T3, 2026-11-25):
# - The scale-invariance, no-op-rewrite and lock-hold tests build the new
#   ``OrgFsRuntime`` / ``LocalOrgFs`` directly (independent of
#   ``MOBE_ORGFS_IMPL``).  The new store has no state-file checkpoint and no
#   per-version snapshot layer, so the write cost is the fsync count and the
#   bytes ``os.write`` puts on disk for one overwrite and one create, compared
#   between a small and a large space.
# - The no-op-rewrite test records commits through the facade's
#   ``store_factory`` seam: a rewrite with identical content commits nothing.
# - The checkpoint-crash test was deleted: the new store's durability across a
#   process exit is C1's ``state/test_state_crash.py``
#   ``test_a_real_process_exit_keeps_confirmed_writes_and_batch_atomicity`` and
#   the runtime's recovery is ``runtime_state/test_startup.py``.
# - Package S (2026-11-25): the two snapshot-layer tests and the journal
#   history test were deleted with the journal store and its per-version
#   snapshots.
# - Lock hold and garbage collection (#2198, 2026-12-23): the lock-hold test
#   times the work done while the space lock is held, so a garbage-collection
#   pause is kept out of the measurement by one full collection before it and
#   automatic collection off during it.  The 0.25 s limit does not move.  A
#   hold that exceeds it reports its wall time and the holding thread's own
#   CPU time side by side: wall far above CPU says the thread was not running,
#   the two close together say real work (a collection pause is real work to
#   both, which is why it is excluded rather than told apart afterwards).
"""One orgfs write must cost the same however large the space is.

2026-10-06: every write rewrote and fsynced the state file of every document
in the space, and kept an in-memory copy of the whole space (every file's full
text) per version, never freed.  With 400 files one write cost ~443 fsyncs,
~281 KB on disk and ~408 KB of permanent memory, and filling the space took
minutes.  A timing test cannot catch that on a small CI space; counting what a
write touches can, because a whole-space rewrite scales with the space.
"""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
import contextlib
import gc
import os
from pathlib import Path
import threading
import time

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import MemoryStores, LocalOrgFs


def _state_space_with_files(path: Path, count: int) -> tuple[OrgFsRuntime, str]:
    runtime = OrgFsRuntime(path, node_id="node-cost", author="user:cost", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    space_id = runtime.facade.create_space("cost").space_id
    for index in range(count):
        runtime.facade.write_text(space_id, f"file-{index}.md", "x" * 200)
    runtime.facade.write_text(space_id, "probe.md", "before")
    return runtime, space_id


def _write_cost(
    path: Path, monkeypatch: pytest.MonkeyPatch, files: int
) -> dict[str, tuple[int, int]]:
    runtime, space_id = _state_space_with_files(path, files)
    try:
        counts = {"fsync": 0, "bytes": 0}
        real_fsync = os.fsync
        real_write = os.write

        def counting_fsync(fd: int) -> None:
            counts["fsync"] += 1
            real_fsync(fd)

        def counting_write(fd: int, data) -> int:
            written = real_write(fd, data)
            counts["bytes"] += written
            return written

        monkeypatch.setattr(os, "fsync", counting_fsync)
        monkeypatch.setattr(os, "write", counting_write)
        cost: dict[str, tuple[int, int]] = {}
        for name, write in (
            ("overwrite", lambda: runtime.facade.write_text(space_id, "probe.md", "after")),
            ("create", lambda: runtime.facade.write_text(space_id, "new.md", "fresh")),
        ):
            counts.update(fsync=0, bytes=0)
            write()
            assert runtime.facade.drain_broadcasts((space_id,), timeout=5.0)
            cost[name] = (counts["fsync"], counts["bytes"])
        monkeypatch.undo()
        return cost
    finally:
        runtime.close()


def test_a_write_costs_the_same_in_a_small_and_a_large_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    small = _write_cost(tmp_path / "small", monkeypatch, 20)
    large = _write_cost(tmp_path / "large", monkeypatch, 200)

    for name in ("overwrite", "create"):
        small_fsyncs, small_bytes = small[name]
        large_fsyncs, large_bytes = large[name]
        assert small_fsyncs == large_fsyncs, (small, large)
        assert abs(large_bytes - small_bytes) <= 64, (small, large)
        assert large_bytes < 4096, (small, large)


class _CommitRecorder:
    """A ``store_factory`` that records the documents each commit appends to."""

    def __init__(self) -> None:
        self.commits: list[str] = []
        self._stores = MemoryStores()
        self.discard = self._stores.discard

    def __call__(self, space_id: str, create: bool) -> "_RecordingStore":
        return _RecordingStore(self._stores(space_id, create), self.commits)


class _RecordingStore:
    def __init__(self, inner, commits: list[str]) -> None:
        self._inner = inner
        self._commits = commits

    def __getattr__(self, name):  # type: ignore[no-untyped-def]
        return getattr(self._inner, name)

    def commit(self, batch, *args, **kwargs):  # type: ignore[no-untyped-def]
        self._commits.extend(doc_id for doc_id, _update in batch.appends)
        return self._inner.commit(batch, *args, **kwargs)


class _HoldProbe:
    """Wrap the space lock and time every hold.

    ``holds`` holds, for each hold, the wall time and the CPU time the holding
    thread itself used.  #2198: the two are reported together, because a wall
    time far above the CPU time says the thread was not running (a machine
    pause), while the two close together say the hold did real work.  A
    garbage-collection pause is real work to the second number as well, which
    is why the test keeps collection out of the measurement instead.
    """

    def __init__(self, lock: threading.RLock) -> None:
        self.lock = lock
        self._state_lock = threading.Lock()
        self._started: dict[int, list[float]] = {}
        self._cpu_started: dict[int, list[float]] = {}
        self._holder_threads: dict[int, threading.Thread] = {}
        self.holds: list[tuple[float, float]] = []
        self.waiters = 0
        self.holders = 0
        self.holder_alive = False
        self.max_waiters = 0
        self.max_holders = 0

    def snapshot(self) -> tuple[int, int, bool]:
        with self._state_lock:
            return self.waiters, self.holders, self.holder_alive

    def __enter__(self):
        with self._state_lock:
            self.waiters += 1
            self.max_waiters = max(self.max_waiters, self.waiters)
        self.lock.acquire()
        ident = threading.get_ident()
        with self._state_lock:
            self.waiters -= 1
            self._started.setdefault(ident, []).append(time.perf_counter())
            self._cpu_started.setdefault(ident, []).append(time.thread_time())
            self._holder_threads[ident] = threading.current_thread()
            self.holders = len(self._holder_threads)
            self.max_holders = max(self.max_holders, self.holders)
            self.holder_alive = all(
                thread.is_alive() for thread in self._holder_threads.values()
            )
        return self

    def __exit__(self, exc_type, exc, traceback):  # type: ignore[no-untyped-def]
        del exc_type, exc, traceback
        ident = threading.get_ident()
        with self._state_lock:
            started = self._started[ident].pop()
            self.holds.append(
                (time.perf_counter() - started, time.thread_time() - self._cpu_started[ident].pop())
            )
            if not self._started[ident]:
                del self._started[ident]
                del self._cpu_started[ident]
                del self._holder_threads[ident]
            self.holders = len(self._holder_threads)
            self.holder_alive = bool(self._holder_threads) and all(
                thread.is_alive() for thread in self._holder_threads.values()
            )
        self.lock.release()


@pytest.mark.perf_bound
def test_identical_directory_documents_create_no_tree_commits() -> None:
    store = _CommitRecorder()
    facade = LocalOrgFs(author="user:cost", store_factory=store, store_discard=store.discard, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    try:
        space_id = facade.create_space("noop-writes").space_id
        documents = {
            "links/device.js": "export default { device: 'node-a' };\n",
            "directory/users.js": "export default ['user:owner'];\n",
            "directory/routes.js": "export default { hq: 'chat-1' };\n",
        }
        facade.mkdir(space_id, "links")
        facade.mkdir(space_id, "directory")
        for path, content in documents.items():
            facade.write_text(space_id, path, content)
        before = tuple(store.commits)
        assert before
        for path, content in documents.items():
            facade.write_text(space_id, path, content)
        assert tuple(store.commits) == before
    finally:
        assert facade.close_effects()


LOCK_HOLD_LIMIT_SECONDS = 0.250


@pytest.fixture
def automatic_collection_restored():
    """Fail unless the test leaves automatic garbage collection as it found it.

    #2198: collection is state of the whole process, shared with every other
    test in the shard.  This is checked after the test body has returned or
    raised, so a test that fails for its own reason is still caught here if it
    also left collection off.
    """

    was_enabled = gc.isenabled()
    yield
    assert gc.isenabled() == was_enabled, (
        f"automatic garbage collection was {'on' if was_enabled else 'off'} before the test "
        f"and is {'on' if gc.isenabled() else 'off'} after it"
    )


@contextlib.contextmanager
def _no_collection_while_measuring():
    """Keep garbage-collection pauses out of the timed holds (#2198).

    A full collection of a test process that holds a CI shard's worth of tests
    takes longer than the lock-hold limit, and when it starts inside a hold it
    is charged to that hold.  One full collection runs first, so the measurement
    starts from a collected heap, and automatic collection stays off until the
    block ends.  The former state is restored in ``finally``, so a failing test
    restores it too.
    """

    gc.collect()
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


@pytest.mark.perf_bound
def test_space_authority_lock_hold_stays_below_250ms_during_list_write_mix(
    automatic_collection_restored: None,
) -> None:
    """No hold of the space lock lasts 250 ms while lists and writes overlap.

    #2198: the limit is on the work done while holding the lock.  A garbage
    collection pause that begins inside a hold is not that work (#2198 measured
    one at 0.38 s in a process with about 11,000 collected tests, next to holds
    of about 3 ms), so collection is kept out of the measurement.  Work that
    really holds the lock for longer still fails: the limit is unchanged.
    """

    facade = LocalOrgFs(author="user:cost", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    try:
        space_id = facade.create_space("lock-hold").space_id
        facade.write_text(space_id, "probe.md", "seed")
        original = facade._space_locks[space_id]  # noqa: SLF001
        probe = _HoldProbe(original)
        facade._space_locks[space_id] = probe  # type: ignore[assignment]  # noqa: SLF001

        finished = threading.Event()

        def write() -> None:
            try:
                for index in range(25):
                    facade.write_text(space_id, "probe.md", f"value-{index}")
            finally:
                finished.set()

        with _no_collection_while_measuring():
            writer = threading.Thread(target=write, name="orgfs-lock-hold-probe")
            writer.start()
            try:
                while not finished.wait(0.001):
                    facade.spaces()
                    waiters, holders, holder_alive = probe.snapshot()
                    assert waiters >= 0
                    assert holders in {0, 1}
                    assert holder_alive is bool(holders)
            finally:
                writer.join(2)
            assert not writer.is_alive()
        assert probe.snapshot() == (0, 0, False)
        assert probe.max_holders == 1
        assert probe.max_waiters >= 1
        assert probe.holds
        wall, cpu = max(probe.holds, key=lambda hold: hold[0])
        assert wall < LOCK_HOLD_LIMIT_SECONDS, (
            f"the longest hold of the space lock took {wall:.4f}s wall and {cpu:.4f}s of the "
            f"holding thread's own CPU time, limit {LOCK_HOLD_LIMIT_SECONDS}s; wall far above "
            "CPU means the thread was not running, the two close together mean real work"
        )
    finally:
        assert facade.close_effects()
