# Decision record (file header; no inline comments by repository rule):
# - Covers KP-214 GC-in-turn finalizer regression: real finalizer objects
#   (LocalOrgFs/FacadeEffects, BlobAuthority, OrgFsRuntime, OrgContextMesh)
#   collected during an actor turn must record zero blocking waits on
#   TurnGuard while still draining their EffectLane threads off-turn within
#   a bounded deadline, and main-thread GC must preserve synchronous release
#   for FD hygiene and Windows temp-directory cleanup.
"""Tests for off-turn finalizer release and GC-in-turn blocking guard."""

from __future__ import annotations

from contextlib import contextmanager
import gc
from pathlib import Path
import threading
import time

import pytest

from mobe.core.domain.cells.kinds.org.mesh import OrgContextMesh
from mobe.core.domain.cells.kinds.org.store import OrgContextStore
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.runtime import (
    OrgFsRuntime,
)
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import (
    LocalOrgFs,
)
from mobe.core.edge.adapters.storage.replicated_spaces.storage.blob_authority import (
    BlobAuthority,
)
from mobe.core.engine import turn_observer
from mobe.core.engine.contracts import ActorSpec
from mobe.core.engine.port.host import create_actor_host
from tests.support.turn_guard import TurnGuard

ROOT = Path(__file__).resolve().parents[4]


@contextmanager
def _turn_guard():
    previous_wrapper = turn_observer._wrapper
    guard = TurnGuard(ROOT, threshold=0.0)
    guard.install()
    try:
        yield guard
    finally:
        guard.uninstall()
        if previous_wrapper is not None:
            turn_observer.install(previous_wrapper)


class _StubRegistration:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _StubSession:
    def subscribe(self, _key_expr: str, _callback) -> _StubRegistration:
        return _StubRegistration()

    def declare_queryable(self, _key_expr: str, _handler) -> _StubRegistration:
        return _StubRegistration()

    def put(self, _key_expr: str, _payload: bytes) -> None:
        return None

    def get(self, _key_expr: str, **_kwargs) -> list:
        return []

    def close(self) -> None:
        return None


def _wait_threads_exit(threads: tuple[threading.Thread, ...], timeout: float = 2.0) -> list[str]:
    deadline = time.monotonic() + timeout
    while any(thread.is_alive() for thread in threads) and time.monotonic() < deadline:
        time.sleep(0.01)
    return [thread.name for thread in threads if thread.is_alive()]


def _wait_lanes_idle(lanes: tuple[object, ...], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if all(lane.snapshot().outstanding == 0 for lane in lanes):
            return
        time.sleep(0.005)
    raise AssertionError("effect lanes did not settle before GC")


def _facade_lanes(facade: LocalOrgFs) -> tuple[object, ...]:
    lanes: list[object] = [owner.effects for owner in facade._space_state_owners.values()]
    if facade._effect_lane is not None:
        lanes.append(facade._effect_lane)
    if facade._network_effect_lane is not None:
        lanes.append(facade._network_effect_lane)
    return tuple(lanes)


def _make_target(
    kind: str, tmp_path: Path, host
) -> tuple[object, tuple[threading.Thread, ...], object | None]:
    if kind == "facade_effects":
        facade = LocalOrgFs(actor_host=host)
        facade.create_space("turn-guard-space")
        lanes = _facade_lanes(facade)
        _wait_lanes_idle(lanes)
        threads = tuple(thread for lane in lanes for thread in lane._threads)
        assert threads and all(thread.is_alive() for thread in threads)
        return facade, threads, None
    if kind == "blob_authority":
        blobs = BlobAuthority(tmp_path / "blobs", actor_host=host)
        threads = tuple(blobs._effects._threads)
        assert threads and all(thread.is_alive() for thread in threads)
        return blobs, threads, blobs._store
    if kind == "orgfs_runtime":
        runtime = OrgFsRuntime(
            tmp_path / "runtime-state",
            node_id="node-a",
            author="user:owner",
            actor_host=host,
        )
        runtime.facade.create_space("runtime-space")
        lanes = (runtime.blobs._effects, *_facade_lanes(runtime.facade))
        _wait_lanes_idle(lanes)
        threads = tuple(thread for lane in lanes for thread in lane._threads)
        assert threads and all(thread.is_alive() for thread in threads)
        return runtime, threads, runtime.blobs._store
    if kind == "org_context_mesh":
        mesh = OrgContextMesh(
            _StubSession(),
            OrgContextStore(tmp_path / "org-context"),
            "node-a",
            actor_host=host,
        )
        threads = tuple(mesh._effects._threads)
        assert threads and all(thread.is_alive() for thread in threads)
        return mesh, threads, None
    raise ValueError(f"unknown target kind: {kind}")


@pytest.mark.parametrize(
    "kind",
    ["facade_effects", "blob_authority", "orgfs_runtime", "org_context_mesh"],
)
def test_gc_in_actor_turn_records_no_blocking_wait_and_drains_lanes(
    kind: str, tmp_path: Path
) -> None:
    with _turn_guard() as guard:
        host = create_actor_host()
        gc_was_enabled = gc.isenabled()
        cell = None
        try:
            done = threading.Event()

            def handler(_command: object) -> None:
                gc.collect()
                done.set()

            cell = host.spawn(
                ActorSpec(
                    name=f"gc-probe-{kind}",
                    handler_factory=lambda: handler,
                    mailbox_capacity=4,
                )
            )
            gc.collect()
            gc.disable()
            target, threads, blob_store = _make_target(kind, tmp_path, host)
            cycle: list[object] = [target]
            cycle.append(cycle)
            del target
            del cycle
            cell.tell("collect")
            assert done.wait(5.0)
            hits = [
                (key, entry[0], round(entry[2], 6))
                for key, entry in guard.sites.items()
                if key[0] == f"gc-probe-{kind}"
            ]
            assert hits == [], f"in-turn GC recorded blocking waits for {kind}: {hits}"
            assert _wait_threads_exit(threads, timeout=2.0) == []
            if blob_store is not None:
                deadline = time.monotonic() + 2.0
                while blob_store._db is not None and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert blob_store._db is None
        finally:
            if gc_was_enabled:
                gc.enable()
            if cell is not None:
                cell.stop(1.0)
            host.shutdown(2.0)


def test_main_thread_gc_releases_synchronously(tmp_path: Path) -> None:
    host = create_actor_host()
    try:
        facade = LocalOrgFs(actor_host=host)
        facade.create_space("sync-space")
        lanes = _facade_lanes(facade)
        _wait_lanes_idle(lanes)
        facade_threads = tuple(thread for lane in lanes for thread in lane._threads)
        blobs = BlobAuthority(tmp_path / "sync-blobs", actor_host=host)
        blob_threads = tuple(blobs._effects._threads)
        store = blobs._store
        assert all(thread.is_alive() for thread in (*facade_threads, *blob_threads))

        cycle: list[object] = [facade, blobs]
        cycle.append(cycle)
        del facade
        del blobs
        del cycle

        gc.collect()

        assert [thread.name for thread in facade_threads if thread.is_alive()] == []
        assert [thread.name for thread in blob_threads if thread.is_alive()] == []
        assert store._db is None
    finally:
        host.shutdown(2.0)


def test_release_off_turn_main_thread_runs_inline_and_worker_thread_offloads(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import functools
    import logging
    from mobe.kernel import release_off_turn

    main_tid = threading.get_ident()
    ran_main: list[int] = []
    release_off_turn(lambda: ran_main.append(threading.get_ident()))
    assert ran_main == [main_tid]

    class _FailingOwner:
        def close(self, _timeout: float = 0.0) -> None:
            reaper_tids.append(threading.get_ident())
            raise RuntimeError("synthetic close failure")

    worker_tid_box: list[int] = []
    reaper_tids: list[int] = []
    finished = threading.Event()
    failing = _FailingOwner()

    def succeeding_close() -> None:
        reaper_tids.append(threading.get_ident())
        finished.set()

    def run_on_worker() -> None:
        worker_tid_box.append(threading.get_ident())
        release_off_turn(functools.partial(failing.close, 1.0))
        release_off_turn(succeeding_close)

    with caplog.at_level(logging.WARNING, logger="mobe.core.engine.off_turn_release"):
        worker = threading.Thread(target=run_on_worker, daemon=True)
        worker.start()
        worker.join(2.0)
        assert finished.wait(2.0)

    assert len(reaper_tids) == 2
    assert reaper_tids[0] == reaper_tids[1]
    assert reaper_tids[0] != main_tid
    assert reaper_tids[0] != worker_tid_box[0]
    assert any(
        "_FailingOwner.close" in record.getMessage() and record.exc_info is not None
        for record in caplog.records
    )

