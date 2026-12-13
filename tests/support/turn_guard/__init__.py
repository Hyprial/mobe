# Decision record (file header; no inline comments by repository rule):
# - KP-213 CI hard gate, runtime half (owner ruling 2026-12-07,
#   kp213-actor-audit sections 2.5, 3.1 and 4.2). Adapted from the t2ds
#   audit prototype (kp213/guard/turn_guard.py, read-only reference).
# - Turn marking goes through the product hook mobe.core.engine.turn_observer,
#   not a monkeypatch of AbiEngine._factory, so an engine refactor cannot
#   silently detach the guard.
# - Patched primitives: Event.wait, Condition.wait, Queue.get, time.sleep,
#   Future.result, Thread.join, Popen.wait. Locks are immutable C types and
#   stay uncovered; the AST check covers acquire. A wait that returns without
#   blocking (set event, done future, queue with an item, zero sleep) is free.
# - Attribution (section 2.5 filters): the innermost frame below the guard is
#   classified, product or not. Stdlib frames are walked past; a wait inside
#   Thread.start or an executor submit is the thread start handshake and is
#   dropped. The first non-stdlib frame decides: under tests/ it is a test
#   double and is dropped; under src/mobe it is the site; third-party frames
#   are walked past to the first mobe frame, unless a tests/ frame comes
#   first. Dropped waits are counted by reason, never silently lost.
# - No defensive branches (t2dp 2026-12-07): every check left here is
#   reachable and a self-test kills its mutant. The walk has no end-of-stack
#   case because the guard's own turn frame (under the root's tests/) is
#   always on the stack of a wait inside a turn; a root that does not match
#   the frame paths fails loudly instead of dropping every wait. A
#   site-packages test inside the stdlib walk is gone: the next walk passes
#   third-party frames anyway, so it changed no result. The process pool
#   submit handshake is gone: no product code uses ProcessPoolExecutor and
#   its only wait (manager thread start) matches threading start first. The
#   thread pool submit handshake stays: its idle semaphore waits with
#   timeout 0 before any thread starts.
# - Results are aggregated per process (no row cap): one JSON document per
#   pytest process, merged by scripts/ci/actor_turn_waits.py aggregate.
# - The guard only records; CI aggregates every process report so one run
#   lists every new site.
"""Runtime guard that records blocking waits inside actor turns."""

from __future__ import annotations

import concurrent.futures
import json
import os
import queue as queue_module
import subprocess
import sys
import sysconfig
import threading
import time
from collections import Counter
from pathlib import Path

THRESHOLD_S = 0.0005
FORMAT = 1
_GUARD_FILE = os.path.normcase(os.path.abspath(__file__))
_STDLIB = os.path.normcase(os.path.abspath(sysconfig.get_paths()["stdlib"])) + os.sep
_HANDSHAKES = (
    ("threading.py", "start"),
    (os.path.join("concurrent", "futures", "thread.py"), "submit"),
)


def _path(frame) -> str:
    return os.path.normcase(os.path.abspath(frame.f_code.co_filename))


class TurnGuard:
    """Turn marker plus primitive patches; one instance per process."""

    def __init__(self, root: Path, threshold: float = THRESHOLD_S) -> None:
        self.threshold = threshold
        self.root = Path(root).resolve()
        self._src = os.path.normcase(str(self.root / "src" / "mobe")) + os.sep
        self._tests = os.path.normcase(str(self.root / "tests")) + os.sep
        self._local = threading.local()
        self._lock = threading.Lock()
        self.turns: Counter = Counter()
        self.sites: dict[tuple, list] = {}
        self.dropped: Counter = Counter()
        self._restore: list[tuple[object, str, object]] = []

    def wrap(self, name: str, handler):
        local = self._local
        turns = self.turns
        lock = self._lock

        def turn(command: object) -> object:
            previous = getattr(local, "turn", None)
            with lock:
                turns[name] += 1
            local.turn = name
            try:
                return handler(command)
            finally:
                local.turn = previous

        return turn

    def in_turn(self) -> bool:
        local = self._local
        return getattr(local, "turn", None) is not None and not getattr(local, "inside", False)

    def guarded(self, primitive: str, bounded: bool, call):
        local = self._local
        local.inside = True
        started = time.monotonic()
        try:
            return call()
        finally:
            local.inside = False
            elapsed = time.monotonic() - started
            if elapsed > self.threshold:
                self.note(primitive, bounded, elapsed, sys._getframe(1))

    def classify(self, frame) -> tuple[str, tuple | None]:
        while _path(frame) == _GUARD_FILE:
            frame = frame.f_back
        while (path := _path(frame)).startswith(_STDLIB):
            for suffix, function in _HANDSHAKES:
                if path.endswith(os.sep + suffix) and frame.f_code.co_name == function:
                    return "stdlib-handshake", None
            frame = frame.f_back
        while not (path := _path(frame)).startswith((self._tests, self._src)):
            frame = frame.f_back
        if path.startswith(self._tests):
            return "test-double", None
        relative = Path(path).relative_to(self.root).as_posix()
        return "site", (relative, frame.f_code.co_qualname, frame.f_lineno)

    def note(self, primitive: str, bounded: bool, seconds: float, frame) -> None:
        actor = getattr(self._local, "turn", None)
        reason, site = self.classify(frame)
        with self._lock:
            if site is None:
                self.dropped[reason] += 1
                return
            key = (actor, *site[:2], primitive, bool(bounded))
            entry = self.sites.setdefault(key, [0, 0.0, 0.0, set()])
            entry[0] += 1
            entry[1] += seconds
            entry[2] = max(entry[2], seconds)
            entry[3].add(site[2])

    def _patch(self, owner: object, attribute: str, build) -> None:
        original = getattr(owner, attribute)
        self._restore.append((owner, attribute, original))
        setattr(owner, attribute, build(original))

    def install(self) -> None:
        from mobe.core.engine import turn_observer

        turn_observer.install(self.wrap)
        guard = self

        def event_wait(original):
            def wait(event, timeout=None):
                if not guard.in_turn() or event.is_set():
                    return original(event, timeout)
                return guard.guarded("Event.wait", timeout is not None, lambda: original(event, timeout))
            return wait

        def condition_wait(original):
            def wait(condition, timeout=None):
                if not guard.in_turn():
                    return original(condition, timeout)
                return guard.guarded("Condition.wait", timeout is not None, lambda: original(condition, timeout))
            return wait

        def queue_get(original):
            def get(queue, block=True, timeout=None):
                if not guard.in_turn() or not block:
                    return original(queue, block, timeout)
                try:
                    return original(queue, False)
                except queue_module.Empty:
                    pass
                return guard.guarded("Queue.get", timeout is not None, lambda: original(queue, block, timeout))
            return get

        def sleep(original):
            def patched(seconds):
                if not guard.in_turn() or seconds <= 0:
                    return original(seconds)
                return guard.guarded("time.sleep", True, lambda: original(seconds))
            return patched

        def future_result(original):
            def result(future, timeout=None):
                if not guard.in_turn() or future.done():
                    return original(future, timeout)
                return guard.guarded("Future.result", timeout is not None, lambda: original(future, timeout))
            return result

        def thread_join(original):
            def join(thread, timeout=None):
                if not guard.in_turn() or not thread.is_alive():
                    return original(thread, timeout)
                return guard.guarded("Thread.join", timeout is not None, lambda: original(thread, timeout))
            return join

        def popen_wait(original):
            def wait(process, timeout=None):
                if not guard.in_turn() or process.returncode is not None:
                    return original(process, timeout)
                return guard.guarded("Popen.wait", timeout is not None, lambda: original(process, timeout))
            return wait

        self._patch(threading.Event, "wait", event_wait)
        self._patch(threading.Condition, "wait", condition_wait)
        self._patch(queue_module.Queue, "get", queue_get)
        self._patch(time, "sleep", sleep)
        self._patch(concurrent.futures.Future, "result", future_result)
        self._patch(threading.Thread, "join", thread_join)
        self._patch(subprocess.Popen, "wait", popen_wait)

    def uninstall(self) -> None:
        from mobe.core.engine import turn_observer

        while self._restore:
            owner, attribute, original = self._restore.pop()
            setattr(owner, attribute, original)
        turn_observer.uninstall()

    def report(self) -> dict:
        with self._lock:
            sites = [
                {"actor": key[0], "path": key[1], "function": key[2], "primitive": key[3],
                 "bounded": key[4], "hits": value[0], "seconds": round(value[1], 6),
                 "max": round(value[2], 6), "lines": sorted(value[3])}
                for key, value in sorted(self.sites.items(), key=lambda item: tuple(map(str, item[0])))
            ]
            return {"format": FORMAT, "turns": dict(sorted(self.turns.items())),
                    "dropped": dict(sorted(self.dropped.items())), "sites": sites}

    def dump(self, path: Path) -> None:
        Path(path).write_text(json.dumps(self.report(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
