"""The right of one start to create its program; a stop takes it back (#2729).

A start holds its permit while it stops the replaced program, and from the moment
before the client is built (that writes the Agent's files) until it ends. A stop closes
the permit. One lock decides who was first: closed while nobody holds it, the start can
never create anything and is over at once; held, a program may exist and must be stopped.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextvars import ContextVar


class StartPermit:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held = False
        self._wakes: set[Callable[[], None]] = set()
        self.closed = False
        self.refusal = ""

    def hold(self) -> bool:
        with self._lock:
            self._held = not self.closed
            return self._held

    def require(self) -> None:
        if not self.hold():
            raise RuntimeError(self.refusal)

    def release(self) -> None:
        with self._lock:
            self._held = False

    def record(self, note: Callable[[], None]) -> None:
        """Write down a fact of this start, unless a newer start may have written its own."""

        with self._lock:
            if not self.closed:
                note()

    def wake_on_close(self, wake: Callable[[], None]) -> None:
        with self._lock:
            self._wakes.add(wake)

    def close(self, refusal: str) -> bool:
        """Whether this start has created nothing and never will."""

        with self._lock:
            self.refusal = self.refusal or refusal
            self.closed = True
            over, wakes = not self._held, tuple(self._wakes)
        for wake in wakes:
            wake()
        return over


_CURRENT: ContextVar[StartPermit | None] = ContextVar("mobe_start_permit", default=None)
current_start_permit = _CURRENT.get
use_start_permit = _CURRENT.set
