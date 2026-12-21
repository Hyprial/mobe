# Decisions (slice #1550, design gui-polls-and-write-locks §B.5 items 5-6, §B.7):
# - A batch forms only when several write commands wait in the space's lane
#   while the worker is busy, so ``Gate`` parks the worker inside a first
#   write (``gate.md``) until the test has queued every other write and seen
#   them all submitted to the lane; releasing it lets the next command drain
#   the rest in one turn.
# - ``Steps`` records every ``FileOps`` step name (class-level ``before``
#   hook), which is what ``FileStateStore`` calls before each write, fsync,
#   rename and unlink; fsync-class steps are the ones whose name contains
#   ``fsync``.  ``fail`` arms a named step to raise, after letting ``skip``
#   earlier calls of it through (the gate's own commit comes first).
# - Writers run on daemon threads with a bounded join, so a hang is a FAIL.
# - ``open_runtime`` builds a file-backed runtime; the ``runtime`` fixture in
#   conftest.py closes every runtime a test opened.
"""Shared instrumentation for the batched-commit tests."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.edge.adapters.storage.replicated_spaces.state.fileops import FileOps


def open_runtime(path: Path, node: str = "node-batch", author: str = "user:batch") -> OrgFsRuntime:
    return OrgFsRuntime(
        path, node_id=node, author=author,
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry),
    )


class Steps:
    def __init__(self, monkeypatch) -> None:
        self.names: list[str] = []
        self._fail: dict[str, list[int]] = {}
        self._lock = threading.Lock()
        steps = self

        def before(_ops: FileOps, step: str) -> None:
            with steps._lock:
                steps.names.append(step)
                plan = steps._fail.get(step)
                if plan is not None and plan[0] > 0:
                    plan[0] -= 1
                elif plan is not None and plan[1] > 0:
                    plan[1] -= 1
                    raise OSError(f"injected failure at {step}")

        monkeypatch.setattr(FileOps, "before", before)

    def reset(self) -> None:
        with self._lock:
            self.names.clear()

    def fail(self, step: str, times: int = 1, skip: int = 0) -> None:
        with self._lock:
            self._fail[step] = [skip, times]

    def count(self, step: str) -> int:
        with self._lock:
            return self.names.count(step)

    def fsyncs(self) -> int:
        with self._lock:
            return sum(1 for name in self.names if "fsync" in name)


class Outcome:
    def __init__(self) -> None:
        self.value: Any = None
        self.error: BaseException | None = None
        self.done = threading.Event()


def start(target: Callable[[], Any]) -> Outcome:
    outcome = Outcome()

    def run() -> None:
        try:
            outcome.value = target()
        except BaseException as error:
            outcome.error = error
        finally:
            outcome.done.set()

    threading.Thread(target=run, daemon=True).start()
    return outcome


class Gate:
    """Park the lane worker inside the write of ``gate.md``."""

    def __init__(self, facade: Any, space_id: str) -> None:
        self.facade = facade
        self.space_id = space_id
        self.entered = threading.Event()
        self.release = threading.Event()
        real = facade._execute_space_operation
        gate = self

        def execute(operation: Any) -> object:
            if getattr(operation, "node", None) == "gate.md" and not gate.release.is_set():
                gate.entered.set()
                assert gate.release.wait(20)
            return real(operation)

        facade._execute_space_operation = execute
        self.parked = start(lambda: facade.write_text(space_id, "gate.md", "gate"))
        assert self.entered.wait(10)

    def submitted(self) -> int:
        owner = self.facade._space_state_owners[self.space_id]
        with self.facade._lock:
            return len(owner.submitted)

    def queue(self, writes: list[Callable[[], Any]]) -> list[Outcome]:
        """Queue the writes in list order; each one is submitted before the next starts."""

        outcomes = []
        for write in writes:
            expected = self.submitted() + 1
            outcomes.append(start(write))
            wait_until(lambda: self.submitted() >= expected)
        return outcomes

    def open(self, outcomes: list[Outcome], timeout: float = 20) -> None:
        self.release.set()
        assert self.parked.done.wait(timeout) and self.parked.error is None, self.parked.error
        for outcome in outcomes:
            assert outcome.done.wait(timeout), "a queued write never finished"


def wait_until(condition: Callable[[], bool], timeout: float = 10.0) -> None:
    import time

    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "condition never held"
        time.sleep(0.005)
