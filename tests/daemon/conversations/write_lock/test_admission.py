"""Admission for concurrent block writes (#1546, design §B.4).

- At most ``ADMISSION_LIMIT`` (16) ``update_blocks`` run at once; waiting for
  a slot counts against the 2 s budget, waiting for the conversation's own
  lock does not.
- ``resource-exhausted`` is retried at most four times (20/40/80/160 ms plus
  jitter) inside the budget; after it the same error is raised unchanged.
- Daemon close (the facade's ``_effect_closed``) ends the retries at once.

``CapacityFs`` stands in for the space actor's admission so the tests are
deterministic on a loaded host.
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


def test_more_than_64_writers_on_different_conversations_all_succeed_within_capacity() -> None:
    fs = CapacityFs(MemoryFs(), capacity=32, latency=0.01)
    space = private_space(fs)
    barrier = threading.Barrier(WRITERS)

    def write(index: int):
        def run():
            barrier.wait(10)
            return update_blocks(fs, space, _cid(index), lambda v: v.update(key=str(index)))

        return run

    writers = [start(write(index)) for index in range(WRITERS)]
    assert all(writer.join(30) for writer in writers)
    assert [writer.error for writer in writers if writer.error is not None] == []
    assert fs.refused == 0
    assert fs.peak <= blocks_module.ADMISSION_LIMIT
    for index in range(WRITERS):
        assert read_blocks(fs, space, _cid(index)) == {"key": str(index)}
    assert blocks_module._LOCKS == {}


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


def test_a_writer_past_the_budget_waiting_for_a_slot_gets_resource_exhausted(monkeypatch) -> None:
    monkeypatch.setattr(blocks_module, "_ADMISSION", threading.BoundedSemaphore(1))
    monkeypatch.setattr(blocks_module, "ADMISSION_DEADLINE_SECONDS", 0.2)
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
        started = time.monotonic()
        with pytest.raises(StorageError) as raised:
            update_blocks(fs, space, _cid(2), lambda v: v.update(key="2"))
        assert raised.value.code == "resource-exhausted"
        assert 0.15 <= time.monotonic() - started < 2.0
    finally:
        release.set()
    assert holder.join(5) and holder.error is None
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
    monkeypatch.setattr(blocks_module, "RETRY_DELAYS_SECONDS", (1.0, 1.0, 1.0, 1.0))
    monkeypatch.setattr(blocks_module, "ADMISSION_DEADLINE_SECONDS", 10.0)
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
