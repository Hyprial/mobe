"""Each conversation has its own write lock (#1546, design §B.4 and §B.7).

- A change parked on one conversation never blocks a write to another.
- The lock table counts a waiter before it blocks, drops the reference on
  any exception or cancellation, and never deletes an entry while anyone
  holds or waits on it; it is empty once every writer has left.
- Under pytest a thread that holds one conversation lock may not take a
  second, different one; a change may read only its own registered root.
- A child's registered root is locked with it in id order. Reaching an
  unheld root aborts the attempt before the read, nothing is written, and the
  pure callback re-runs once holding both; later writes take both up front.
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

    with pytest.raises(AssertionError, match="one conversation write at a time"):
        update_blocks(fs, space, CONVERSATION_A, nested)
    assert blocks_module._LOCKS == {}
    assert read_blocks(fs, space, CONVERSATION_B) == {}


ROOT_ID = "c.writelockaaaaaaaaaaaaaaaaaar"


class _CountingFs:
    def __init__(self, inner) -> None:
        self.inner = inner
        self.writes: list[str] = []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def write_text(self, space, path, content, **options):
        self.writes.append(path)
        return self.inner.write_text(space, path, content, **options)


def test_a_change_may_not_read_a_conversation_that_is_not_its_root(monkeypatch) -> None:
    monkeypatch.setattr(blocks_module, "_ROOTS", {})
    fs = local_fs()
    space = private_space(fs)

    def peek(values: dict[str, str]) -> None:
        read_blocks(fs, space, CONVERSATION_B)
        values["a"] = "1"

    with pytest.raises(AssertionError, match="not its root"):
        update_blocks(fs, space, CONVERSATION_A, peek)
    assert read_blocks(fs, space, CONVERSATION_A) == {}
    assert blocks_module._LOCKS == {}


def test_reaching_an_unheld_root_reruns_the_pure_change_once_holding_both(monkeypatch) -> None:
    monkeypatch.setattr(blocks_module, "_ROOTS", {})
    fs = _CountingFs(local_fs())
    space = private_space(fs)
    update_blocks(fs, space, ROOT_ID, lambda v: v.update(member="alpha"))
    fs.writes.clear()
    runs: list[tuple[str, ...]] = []

    def child_change(values: dict[str, str]) -> None:
        runs.append(tuple(sorted(blocks_module._LOCKS)))
        if not values.get("seen"):
            blocks_module.bind_root(CONVERSATION_A, ROOT_ID)
        root = read_blocks(fs, space, ROOT_ID)
        values["seen"] = root["member"]

    assert update_blocks(fs, space, CONVERSATION_A, child_change) == {"seen": "alpha"}
    assert runs == [(CONVERSATION_A,), (CONVERSATION_A, ROOT_ID)]
    assert fs.writes == [f"conversations/{CONVERSATION_A}.blocks"]
    assert blocks_module._LOCKS == {}

    runs.clear()
    update_blocks(fs, space, CONVERSATION_A, lambda v: (runs.append(tuple(sorted(blocks_module._LOCKS))),
                                                        read_blocks(fs, space, ROOT_ID), v.update(again="1")))
    assert runs == [(CONVERSATION_A, ROOT_ID)], "a known root is not taken up front"
    assert blocks_module._LOCKS == {}


def test_a_child_write_holds_its_root_so_a_local_root_write_waits(monkeypatch) -> None:
    monkeypatch.setattr(blocks_module, "_ROOTS", {CONVERSATION_A: ROOT_ID})
    fs = local_fs()
    space = private_space(fs)
    parked, release = threading.Event(), threading.Event()
    child = start(lambda: update_blocks(fs, space, CONVERSATION_A, _park(parked, release, "child")))
    try:
        assert parked.wait(5)
        assert set(blocks_module._LOCKS) == {CONVERSATION_A, ROOT_ID}
        root = start(lambda: update_blocks(fs, space, ROOT_ID, lambda v: v.update(root="1")))
        assert not root.join(0.3), "a local root write landed inside a child write"
    finally:
        release.set()
    assert child.join(5) and root.join(5)
    assert (child.error, root.error) == (None, None)
    assert blocks_module._LOCKS == {}


def test_an_unrelated_read_through_the_group_log_fails_loudly(monkeypatch) -> None:
    from types import SimpleNamespace

    from mobe.core.domain.messaging.conversations.groups import GroupLog

    monkeypatch.setattr(blocks_module, "_ROOTS", {})
    fs = local_fs()
    space = private_space(fs)
    placement = SimpleNamespace(fs=lambda: fs, read_fs=lambda: fs, write_space=lambda: space,
                                read_spaces=lambda _fs: (space,))
    log = GroupLog(placement=placement)

    def peek(values: dict[str, str]) -> None:
        log.read_status("g.groupexampleaaaaaaaaaaaaaa")
        values["a"] = "1"

    with pytest.raises(AssertionError, match="not its root"):
        update_blocks(fs, space, CONVERSATION_A, peek)
    assert blocks_module._LOCKS == {}


class _SecondLockCancelled(BaseException):
    pass


def test_a_child_cancelled_on_its_root_lock_drops_both_references(monkeypatch) -> None:
    go = threading.Event()
    made: list[object] = []

    class _Lock:
        def __init__(self) -> None:
            self._lock = threading.RLock()
            made.append(self)

        def acquire(self, *args, **kwargs) -> bool:
            if threading.current_thread().name == "cancel" and self is made[0]:
                assert go.wait(10)
                raise _SecondLockCancelled
            return self._lock.acquire(*args, **kwargs)

        def release(self) -> None:
            self._lock.release()

    monkeypatch.setattr(blocks_module, "_new_lock", _Lock)
    monkeypatch.setattr(blocks_module, "_ROOTS", {CONVERSATION_A: ROOT_ID})
    assert CONVERSATION_A < ROOT_ID
    fs = local_fs()
    space = private_space(fs)
    parked, release = threading.Event(), threading.Event()
    root_holder = start(lambda: update_blocks(fs, space, ROOT_ID, _park(parked, release, "root")))
    try:
        assert parked.wait(5)
        child = start(lambda: update_blocks(fs, space, CONVERSATION_A, lambda v: v.update(x="1")), "cancel")
        assert wait_until(lambda: _entry(ROOT_ID).refs == 2 and _entry(CONVERSATION_A) is not None)
        assert _entry(CONVERSATION_A).refs == 1
        go.set()
        assert child.join(5)
        assert isinstance(child.error, _SecondLockCancelled)
        assert _entry(CONVERSATION_A) is None
        assert _entry(ROOT_ID).refs == 1
    finally:
        release.set()
    assert root_holder.join(5) and root_holder.error is None
    assert blocks_module._LOCKS == {}
    assert read_blocks(fs, space, CONVERSATION_A) == {}
