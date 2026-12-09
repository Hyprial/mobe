# Decision record (file header; no inline comments by repository rule):
# - KP-214 (2026-12-09): GC finalizers (__del__ and weakref.finalize) can
#   execute on an actor turn thread when that thread allocates memory. Any
#   blocking close (EffectLane.close Thread.join, Condition/Event wait,
#   time.sleep, actor stop/drain, host shutdown) must stay off actor turns
#   while still completing full resource release (native engines, SQLite
#   connections, transport registrations, effect lanes).
# - Main-thread inline execution: when called on threading.main_thread(),
#   release_off_turn runs close() synchronously inline so existing tests
#   (tests/conftest.py _fd_hygiene and Windows temporary-directory cleanup)
#   that rely on main-thread gc.collect() releasing FDs before returning keep
#   their synchronous semantics. Neither the native nor the reference actor
#   engine executes actor turns on the main thread (including ask and drain).
# - Non-main threads enqueue onto queue.SimpleQueue (re-entrant during GC)
#   and a lazily started daemon thread ("mobe-off-turn-release") drains
#   callbacks sequentially. Because the worker is a daemon thread, unexecuted
#   queued items at interpreter exit do not block process shutdown; if thread
#   start fails (e.g. during interpreter shutdown), queued callbacks run
#   inline. os.register_at_fork resets state in forked children.
"""Process-wide off-turn finalizer release queue."""

from __future__ import annotations

from collections.abc import Callable
import functools
import logging
import os
import queue
import threading

_LOG = logging.getLogger(__name__)
_queue: queue.SimpleQueue[Callable[[], object]] = queue.SimpleQueue()
_start_lock = threading.RLock()
_worker: threading.Thread | None = None
_starting = False


def _target_name(close: Callable[[], object]) -> str:
    target: object = close
    while isinstance(target, functools.partial):
        target = target.func
    owner = getattr(target, "__self__", None)
    name = getattr(target, "__name__", None)
    if owner is not None and not isinstance(owner, type):
        owner_name = type(owner).__qualname__
        return f"{owner_name}.{name}" if name else owner_name
    qualname = getattr(target, "__qualname__", None)
    if isinstance(qualname, str) and qualname:
        return qualname
    return type(target).__qualname__


def _invoke(close: Callable[[], object]) -> None:
    try:
        close()
    except Exception:
        _LOG.warning(
            "off-turn finalizer release failed for %s",
            _target_name(close),
            exc_info=True,
        )


def _drain(pending: queue.SimpleQueue[Callable[[], object]]) -> None:
    while True:
        try:
            close = pending.get(timeout=1.0)
        except queue.Empty:
            continue
        _invoke(close)


def _ensure_worker(pending: queue.SimpleQueue[Callable[[], object]]) -> bool:
    global _worker, _starting
    with _start_lock:
        worker = _worker
        if worker is not None and worker.is_alive():
            return True
        if _starting:
            return True
        _starting = True
        try:
            thread = threading.Thread(
                target=_drain,
                args=(pending,),
                name="mobe-off-turn-release",
                daemon=True,
            )
            thread.start()
        except RuntimeError:
            return False
        finally:
            _starting = False
        _worker = thread
        return True


def _reset_after_fork() -> None:
    global _queue, _start_lock, _worker, _starting
    _queue = queue.SimpleQueue()
    _start_lock = threading.RLock()
    _worker = None
    _starting = False


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_after_fork)


def release_off_turn(close: Callable[[], object]) -> None:
    """Run ``close`` inline on the main thread, or enqueue off-turn."""

    if threading.current_thread() is threading.main_thread():
        _invoke(close)
        return
    worker = _worker
    if worker is not None and worker.is_alive():
        _queue.put(close)
        return
    pending = _queue
    pending.put(close)
    if _ensure_worker(pending):
        return
    while True:
        try:
            queued = pending.get_nowait()
        except queue.Empty:
            return
        _invoke(queued)


__all__ = ["release_off_turn"]
