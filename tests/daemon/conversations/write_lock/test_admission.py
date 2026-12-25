"""Admission for concurrent block writes (#1546, design §B.4).

- At most ``ADMISSION_LIMIT`` (16) ``update_blocks`` run at once. Waiting for
  a slot has no deadline (a slow burst queues as it did on the old global
  lock); daemon close ends the wait.
- ``resource-exhausted`` is retried at most four times (20/40/80/160 ms plus
  jitter) inside the 2 s budget; after it the same error is raised unchanged.
- Daemon close (the facade's ``_effect_closed``) ends the retries at once.

``CapacityFs`` stands in for the space actor's admission; ``MemoryFs`` makes
the budget path independent of the host's fsync speed.
"""

from __future__ import annotations

import threading
import time

import pytest

from mobe.core.domain.messaging.conversations.record import blocks as blocks_module
from mobe.core.domain.messaging.interface import read_blocks, update_blocks
from mobe.core.runtime.ports import StorageError
from tests.daemon.conversations.write_lock.lock_support import (
    CapacityFs,
    MemoryFs,
    local_fs,
    private_space,
    start,
    wait_until,
)

WRITERS = 80


def _cid(index: int) -> str:
    return f"c.admission{index:019d}"


def _burst(fs) -> tuple[str, list]:
    space = private_space(fs)
    barrier = threading.Barrier(WRITERS)

    def write(index: int):
        def run():
            barrier.wait(30)
            return update_blocks(fs, space, _cid(index), lambda v: v.update(key=str(index)))

        return run

    writers = [start(write(index)) for index in range(WRITERS)]
    assert all(writer.join(120) for writer in writers)
    assert [writer.error for writer in writers if writer.error is not None] == []
    for index in range(WRITERS):
        assert read_blocks(fs, space, _cid(index)) == {"key": str(index)}
    assert blocks_module._LOCKS == {}
    return space, writers


def test_more_than_64_writers_on_the_real_store_all_succeed() -> None:
    fs = CapacityFs(local_fs(), capacity=32)
    _burst(fs)
    assert fs.refused == 0
    assert fs.peak <= blocks_module.ADMISSION_LIMIT


def test_more_than_64_writers_stay_under_a_capacity_below_the_writer_count() -> None:
    fs = CapacityFs(MemoryFs(), capacity=32, latency=0.01)
    _burst(fs)
    assert fs.refused == 0
    assert fs.peak <= blocks_module.ADMISSION_LIMIT


def test_a_shrunken_capacity_is_absorbed_by_the_retry_budget() -> None:
    fs = CapacityFs(MemoryFs(), capacity=8, latency=0.01, max_refusals=8)
    _burst(fs)
    assert fs.refused > 0


def test_resource_exhausted_is_retried_four_times_then_raised_unchanged() -> None:
    fs = CapacityFs(local_fs())
    space = private_space(fs)
    fs.exhausted = True
    started = time.monotonic()
    with pytest.raises(StorageError) as raised:
        update_blocks(fs, space, _cid(1), lambda v: v.update(key="1"))
    elapsed = time.monotonic() - started
    assert raised.value.code == "resource-exhausted"
    assert raised.value.message == "test capacity is full"
    assert fs.writes == 5
    assert 0.3 <= elapsed < blocks_module.ADMISSION_DEADLINE_SECONDS
    assert blocks_module._LOCKS == {}


def test_a_transient_resource_exhausted_is_absorbed() -> None:
    fs = CapacityFs(local_fs())
    space = private_space(fs)
    original = fs.write_text
    failures = iter((True, True))

    def flaky(*args, **kwargs):
        if next(failures, False):
            raise StorageError("resource-exhausted")
        return original(*args, **kwargs)

    fs.write_text = flaky
    assert update_blocks(fs, space, _cid(1), lambda v: v.update(key="1")) == {"key": "1"}


def test_a_writer_waiting_for_a_slot_past_the_budget_still_writes(monkeypatch) -> None:
    monkeypatch.setattr(blocks_module, "_ADMISSION", threading.BoundedSemaphore(1))
    monkeypatch.setattr(blocks_module, "ADMISSION_DEADLINE_SECONDS", 0.1)
    fs = local_fs()
    space = private_space(fs)
    parked, release = threading.Event(), threading.Event()

    def park(values):
        parked.set()
        assert release.wait(10)
        values["held"] = "1"

    holder = start(lambda: update_blocks(fs, space, _cid(1), park))
    try:
        assert parked.wait(5)
        waiter = start(lambda: update_blocks(fs, space, _cid(2), lambda v: v.update(key="2")))
        time.sleep(0.3)
        assert waiter.alive, "the slot wait ended before a slot was free"
    finally:
        release.set()
    assert holder.join(5) and holder.error is None
    assert waiter.join(5) and waiter.error is None
    assert read_blocks(fs, space, _cid(2)) == {"key": "2"}
    assert blocks_module._LOCKS == {}


def test_closing_the_daemon_ends_a_slot_wait(monkeypatch) -> None:
    monkeypatch.setattr(blocks_module, "_ADMISSION", threading.BoundedSemaphore(1))
    fs = CapacityFs(local_fs())
    space = private_space(fs)
    parked, release = threading.Event(), threading.Event()

    def park(values):
        parked.set()
        assert release.wait(10)
        values["held"] = "1"

    holder = start(lambda: update_blocks(fs, space, _cid(1), park))
    try:
        assert parked.wait(5)
        waiter = start(lambda: update_blocks(fs, space, _cid(2), lambda v: v.update(key="2")))
        time.sleep(0.1)
        closed_at = time.monotonic()
        fs._effect_closed = True
        assert waiter.join(5)
        assert isinstance(waiter.error, StorageError) and waiter.error.code == "unavailable"
        assert waiter.finished_at - closed_at < 0.5
    finally:
        release.set()
    assert holder.join(5)
    assert read_blocks(fs, space, _cid(2)) == {}
    assert blocks_module._LOCKS == {}


def test_a_nested_write_to_the_same_conversation_takes_no_second_slot(monkeypatch) -> None:
    monkeypatch.setattr(blocks_module, "_ADMISSION", threading.BoundedSemaphore(1))
    monkeypatch.setattr(blocks_module, "ADMISSION_DEADLINE_SECONDS", 0.2)
    fs = local_fs()
    space = private_space(fs)
    calls = []

    def change(values):
        calls.append(dict(values))
        if len(calls) == 1:
            update_blocks(fs, space, _cid(1), lambda current: current.update(inner="1"))
        values["outer"] = "1"

    assert update_blocks(fs, space, _cid(1), change) == {"inner": "1", "outer": "1"}


def test_closing_the_daemon_ends_every_retry_at_once(monkeypatch) -> None:
    """No retry comes due while the writers start; the budget still covers one, so each writer waits for it."""
    monkeypatch.setattr(blocks_module, "RETRY_DELAYS_SECONDS", (30.0, 30.0, 30.0, 30.0))
    monkeypatch.setattr(blocks_module, "ADMISSION_DEADLINE_SECONDS", 60.0)
    fs = CapacityFs(local_fs())
    space = private_space(fs)
    fs.exhausted = True
    writers = [start(lambda i=i: update_blocks(fs, space, _cid(i), lambda v: v.update(key="1"))) for i in range(4)]
    assert wait_until(lambda: fs.writes >= 4)
    closed_at = time.monotonic()
    fs._effect_closed = True
    assert all(writer.join(5) for writer in writers)
    for writer in writers:
        assert isinstance(writer.error, StorageError) and writer.error.code == "resource-exhausted"
        assert writer.finished_at - closed_at < 0.5
    assert fs.writes == 4
    assert blocks_module._LOCKS == {}


def test_closing_a_real_store_ends_a_slot_wait(monkeypatch) -> None:
    monkeypatch.setattr(blocks_module, "_ADMISSION", threading.BoundedSemaphore(1))
    fs = local_fs()
    space = private_space(fs)
    parked, release = threading.Event(), threading.Event()

    def park(values):
        parked.set()
        assert release.wait(10)
        values["held"] = "1"

    holder = start(lambda: update_blocks(fs, space, _cid(1), park))
    try:
        assert parked.wait(5)
        waiter = start(lambda: update_blocks(fs, space, _cid(2), lambda v: v.update(key="2")))
        time.sleep(0.1)
        assert waiter.alive
        closed_at = time.monotonic()
        assert fs.close_effects(timeout=5)
        assert waiter.join(5)
        assert isinstance(waiter.error, StorageError) and waiter.error.code == "unavailable"
        assert waiter.finished_at - closed_at < 0.5
    finally:
        release.set()
    assert holder.join(5)
    assert blocks_module._LOCKS == {}


def test_closing_a_real_store_ends_a_conversation_lock_wait() -> None:
    fs = local_fs()
    space = private_space(fs)
    parked, release = threading.Event(), threading.Event()

    def park(values):
        parked.set()
        assert release.wait(10)
        values["held"] = "1"

    holder = start(lambda: update_blocks(fs, space, _cid(1), park))
    try:
        assert parked.wait(5)
        waiter = start(lambda: update_blocks(fs, space, _cid(1), lambda v: v.update(key="2")))
        assert wait_until(lambda: blocks_module._LOCKS[_cid(1)].refs == 2)
        closed_at = time.monotonic()
        assert fs.close_effects(timeout=5)
        assert waiter.join(5)
        assert isinstance(waiter.error, StorageError) and waiter.error.code == "unavailable"
        assert waiter.finished_at - closed_at < 0.5
        assert blocks_module._LOCKS[_cid(1)].refs == 1
    finally:
        release.set()
    assert holder.join(5)
    assert blocks_module._LOCKS == {}
