# Decision record (file header; no inline comments by repository rule):
# - Kernel does not import core (design 6.1). The core/app caller injects
#   `spawn` (builds the writer's actor spec and spawns it on its actor host)
#   and `admission` (the vocabulary the spawned cell answers with), so this
#   module names no engine type and `import mobe.kernel` loads no `mobe.core`
#   module. The spec stays at the caller, where the actor inventory sees it.
"""Bounded log I/O owner; producer threads only admit immutable bytes."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AppendLog:
    sequence: int
    payload: bytes


@dataclass(frozen=True, slots=True)
class LogWriterStatus:
    accepted: int
    written: int
    failed: int
    rejected: int
    last_error: str | None


class LogWriter:
    """One external-I/O actor owns append order and disk operations.

    Logs are observations, not durable business admission. Rejected and failed
    writes remain observable in a memory projection without recursively logging
    through the failing writer. A timed-out drain retains the accepted queue.
    """

    def __init__(
        self, append: Callable[[bytes], None], *, capacity: int = 4096,
        spawn: Callable[[Callable[[], Callable[[object], None]], int], object] | None = None,
        admission=None,
    ):
        if spawn is None or admission is None:
            raise ValueError("log writer requires an actor host")
        self._append = append
        self._pid = os.getpid()
        self._guard = threading.Condition()
        self._accepted = self._written = self._failed = self._rejected = 0
        self._first_failed_sequence: int | None = None
        self._last_error: str | None = None
        self._closed = False
        self._admission = admission
        self._cell = spawn(lambda: self._handle_append, capacity)

    def submit(self, payload: bytes) -> object:
        """Admit one payload; the result is a member of the injected admission vocabulary."""

        if os.getpid() != self._pid:
            return self._admission.CLOSED
        with self._guard:
            sequence = self._accepted + 1
            result = (
                self._admission.CLOSED
                if self._closed
                else self._cell.tell(AppendLog(sequence, payload))
            )
            if result is self._admission.ACCEPTED:
                self._accepted = sequence
            else:
                self._rejected += 1
            return result

    def _handle_append(self, command: object) -> None:
        if not isinstance(command, AppendLog):
            raise TypeError("unsupported log writer command")
        try:
            self._append(command.payload)
        except Exception as error:
            with self._guard:
                self._failed += 1
                if self._first_failed_sequence is None:
                    self._first_failed_sequence = command.sequence
                # Exception text may contain credentials; keep only its type.
                self._last_error = type(error).__name__
                self._guard.notify_all()
        else:
            with self._guard:
                self._written += 1
                self._guard.notify_all()

    def status(self) -> LogWriterStatus:
        with self._guard:
            return LogWriterStatus(
                self._accepted,
                self._written,
                self._failed,
                self._rejected,
                self._last_error,
            )

    def wait_for_writes(
        self, *, target: int, rejected_at_capture: int, timeout: float = 2.0
    ) -> bool:
        """Wait for an exact accepted prefix without extending it for later logs.

        This observes the asynchronous writer; producers still only enqueue
        immutable bytes. An append failure in this prefix or a refusal already
        visible in the caller's capture returns false; later work cannot
        overturn its result.
        """

        deadline = time.monotonic() + max(0.0, timeout)
        with self._guard:
            if target < 0 or target > self._accepted or not 0 <= rejected_at_capture <= self._rejected:
                raise ValueError("log completion target was not accepted")
            if rejected_at_capture:
                return False
            while self._written + self._failed < target:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._guard.wait(remaining)
            return (
                self._first_failed_sequence is None
                or self._first_failed_sequence > target
            )

    def close(self, timeout: float = 1.0) -> bool:
        if os.getpid() != self._pid:
            return True
        deadline = time.monotonic() + max(0.0, timeout)
        with self._guard:
            self._closed = True
        if not self._cell.drain(timeout=max(0.0, deadline - time.monotonic())).complete:
            return False
        return self._cell.stop(timeout=max(0.0, deadline - time.monotonic()))
