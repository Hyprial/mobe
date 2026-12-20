"""Each conversation has its own write lock (#1546, design §B.4 and §B.7).

- A change parked on one conversation never blocks a write to another.
- The lock table counts a waiter before it blocks, drops the reference on
  any exception or cancellation, and never deletes an entry while anyone
  holds or waits on it; it is empty once every writer has left.
- Under pytest a thread that holds one conversation lock may not take a
  second, different one.
"""

from __future__ import annotations

import threading

import pytest

from mobe.core.domain.messaging.conversations.record import blocks as blocks_module
from mobe.core.domain.messaging.interface import read_blocks, update_blocks
from tests.daemon.conversations.write_lock.lock_support import (
    CONVERSATION_A,
    CONVERSATION_B,
    local_fs,
    private_space,
    start,
    wait_until,
)


def _entry(conversation_id: str):
    return blocks_module._LOCKS.get(conversation_id)


def _park(parked: threading.Event, release: threading.Event, key: str):
    def change(values: dict[str, str]) -> None:
        parked.set()
        assert release.wait(10)
        values[key] = "1"

    return change


def test_a_change_parked_on_b_does_not_block_a_write_to_a() -> None:
    fs = local_fs()
    space = private_space(fs)
    parked, release = threading.Event(), threading.Event()
    holder = start(lambda: update_blocks(fs, space, CONVERSATION_B, _park(parked, release, "b")))
    try:
        assert parked.wait(5)
        writer = start(lambda: update_blocks(fs, space, CONVERSATION_A, lambda v: v.update(a="1")))
        assert writer.join(5), "a write to A waited for B's parked change"
        assert writer.error is None
        assert read_blocks(fs, space, CONVERSATION_A) == {"a": "1"}
    finally:
        release.set()
        assert holder.join(5)
    assert holder.error is None
    assert read_blocks(fs, space, CONVERSATION_B) == {"b": "1"}


def test_similar_ids_never_share_a_lock_and_the_table_empties() -> None:
    fs = local_fs()
    space = private_space(fs)
    parked, release = threading.Event(), threading.Event()
    holder = start(lambda: update_blocks(fs, space, CONVERSATION_A, _park(parked, release, "held")))
    try:
        assert parked.wait(5)
        assert set(blocks_module._LOCKS) == {CONVERSATION_A}
        writer = start(lambda: update_blocks(fs, space, CONVERSATION_B, lambda v: v.update(other="1")))
        assert writer.join(5), "a similar id shared the held lock"
        assert writer.error is None
        assert set(blocks_module._LOCKS) == {CONVERSATION_A}
    finally:
        release.set()
        assert holder.join(5)
    assert blocks_module._LOCKS == {}


def test_a_waiter_is_counted_before_it_blocks_and_keeps_the_entry_alive() -> None:
    fs = local_fs()
    space = private_space(fs)
    first_parked, first_release = threading.Event(), threading.Event()
    second_parked, second_release = threading.Event(), threading.Event()
    first = start(lambda: update_blocks(fs, space, CONVERSATION_A, _park(first_parked, first_release, "one")))
    try:
        assert first_parked.wait(5)
        lock = _entry(CONVERSATION_A).lock
        assert _entry(CONVERSATION_A).refs == 1
        second = start(lambda: update_blocks(fs, space, CONVERSATION_A, _park(second_parked, second_release, "two")))
        assert wait_until(lambda: _entry(CONVERSATION_A).refs == 2), "the waiter was not counted"
        assert not second_parked.is_set()
        first_release.set()
        assert first.join(5)
        assert second_parked.wait(5)
        assert _entry(CONVERSATION_A) is not None and _entry(CONVERSATION_A).lock is lock
        assert _entry(CONVERSATION_A).refs == 1
        third = start(lambda: update_blocks(fs, space, CONVERSATION_A, lambda v: v.update(three="1")))
        assert wait_until(lambda: _entry(CONVERSATION_A).refs == 2)
        assert _entry(CONVERSATION_A).lock is lock
    finally:
        first_release.set()
        second_release.set()
    assert second.join(5) and third.join(5)
    assert (first.error, second.error, third.error) == (None, None, None)
    assert read_blocks(fs, space, CONVERSATION_A) == {"one": "1", "two": "1", "three": "1"}
    assert blocks_module._LOCKS == {}


class _Cancelled(BaseException):
    pass


class _CancellableLock:
    """A real RLock whose acquire is cancelled on the thread named ``cancel``."""

    def __init__(self, go: threading.Event) -> None:
        self._lock = threading.RLock()
        self._go = go

    def acquire(self, *args, **kwargs) -> bool:
        if threading.current_thread().name == "cancel":
            assert self._go.wait(10)
            raise _Cancelled
        return self._lock.acquire(*args, **kwargs)

    def release(self) -> None:
        self._lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.release()


def test_a_cancelled_waiter_drops_its_reference_and_the_holder_keeps_the_entry(monkeypatch) -> None:
    go = threading.Event()
    monkeypatch.setattr(blocks_module, "_new_lock", lambda: _CancellableLock(go))
    fs = local_fs()
    space = private_space(fs)
    parked, release = threading.Event(), threading.Event()
    holder = start(lambda: update_blocks(fs, space, CONVERSATION_A, _park(parked, release, "held")))
    try:
        assert parked.wait(5)
        cancelled = start(lambda: update_blocks(fs, space, CONVERSATION_A, lambda v: v.update(x="1")), "cancel")
        assert wait_until(lambda: _entry(CONVERSATION_A).refs == 2)
        go.set()
        assert cancelled.join(5)
        assert isinstance(cancelled.error, _Cancelled)
        assert _entry(CONVERSATION_A) is not None and _entry(CONVERSATION_A).refs == 1
    finally:
        release.set()
    assert holder.join(5) and holder.error is None
    assert blocks_module._LOCKS == {}
    assert read_blocks(fs, space, CONVERSATION_A) == {"held": "1"}


def test_an_exception_in_the_change_releases_the_reference() -> None:
    fs = local_fs()
    space = private_space(fs)

    def fail(values: dict[str, str]) -> None:
        raise PermissionError

    with pytest.raises(PermissionError):
        update_blocks(fs, space, CONVERSATION_A, fail)
    assert blocks_module._LOCKS == {}


def test_a_thread_holding_one_conversation_lock_may_not_take_another() -> None:
    fs = local_fs()
    space = private_space(fs)

    def nested(values: dict[str, str]) -> None:
        update_blocks(fs, space, CONVERSATION_B, lambda v: v.update(b="1"))
        values["a"] = "1"

    with pytest.raises(AssertionError, match="conversation lock"):
        update_blocks(fs, space, CONVERSATION_A, nested)
    assert blocks_module._LOCKS == {}
    assert read_blocks(fs, space, CONVERSATION_B) == {}
