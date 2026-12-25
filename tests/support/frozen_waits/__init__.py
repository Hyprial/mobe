"""A bounded wait that does not charge the time the process stood still (#2866).

Decision record (file header; no inline comments by repository rule):
- A collection of a large test process holds the interpreter for a second or
  more. No thread runs in that time, so a wall-clock deadline can pass before
  the awaited work had a chance to start. The deadline here moves by the time
  the process stood still; the work keeps its budget of running time, and that
  budget is not longer than before.
- ``FreezeMeter`` measures the pauses on a thread of its own that does nothing
  else. A predicate that waits for a lock, or is slow for another reason, does
  not stop that thread and is charged in full.
- Only a pause longer than ``FROZEN_STEP`` counts; shorter ones are ordinary
  scheduling. ``FROZEN_CREDIT`` bounds the sum.
- A pause that has not been recorded yet counts as well: after a freeze the
  waiting thread may run before the measuring thread.
- The deadline also holds for a predicate that comes true: true too late fails.
  A predicate that never returns is not interrupted.
- The clock is bound at import, because callers replace ``time.monotonic``.
- A timeout reports the caller's state and the stack of every thread. The state
  is read on a separate thread with a bound: a lock held by the stuck thread
  must not hide the stacks.
"""

from __future__ import annotations

import sys
import threading
import time
import traceback
from collections.abc import Callable

FROZEN_STEP = 0.25
FROZEN_CREDIT = 60.0
BEAT_SECONDS = 0.02
STATE_SECONDS = 2.0


class FreezeMeter:
    """Measure how long no thread of this process could run, while the context is open."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._mark = (0.0, clock())
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="frozen-wait-meter", daemon=True)

    def __enter__(self) -> FreezeMeter:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join()

    def _run(self) -> None:
        while not self._stop.wait(BEAT_SECONDS):
            self.beat()

    def beat(self) -> None:
        now = self._clock()
        self._mark = (self._frozen_at(now), now)

    def frozen(self) -> float:
        return min(FROZEN_CREDIT, self._frozen_at(self._clock()))

    def _frozen_at(self, now: float) -> float:
        total, last = self._mark
        pause = now - last
        return total + pause if pause > FROZEN_STEP else total


def wait_unfrozen(
    predicate: Callable[[], bool],
    *,
    timeout: float,
    description: str,
    state: Callable[[], object] | None = None,
    interval: float = 0.005,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Wait until ``predicate`` holds, for ``timeout`` seconds of running time."""

    started = clock()
    with FreezeMeter() as meter:
        while True:
            holds = predicate()
            elapsed, frozen = clock() - started, meter.frozen()
            if elapsed - frozen > timeout:
                raise AssertionError(_report(description, timeout, elapsed, frozen, holds, state))
            if holds:
                return
            time.sleep(interval)


def _report(
    description: str,
    timeout: float,
    elapsed: float,
    frozen: float,
    holds: bool,
    state: Callable[[], object] | None,
) -> str:
    lines = [
        f"timed out waiting for {description}",
        f"limit {timeout:.1f}s, elapsed {elapsed:.3f}s, of which frozen {frozen:.3f}s"
        + ("; it came true, but too late" if holds else ""),
    ]
    if state is not None:
        lines.append(f"state: {_read_state(state)}")
    names = {thread.ident: thread.name for thread in threading.enumerate()}
    for ident, frame in sys._current_frames().items():
        lines.append(f"-- thread {names.get(ident, ident)}")
        lines.extend(entry.rstrip() for entry in traceback.format_stack(frame)[-6:])
    return "\n".join(lines)


def _read_state(state: Callable[[], object]) -> object:
    outcome: list[object] = []

    def read() -> None:
        try:
            outcome.append(state())
        except Exception as error:
            outcome.append(f"could not be read: {error!r}")

    reader = threading.Thread(target=read, name="frozen-wait-state", daemon=True)
    reader.start()
    reader.join(STATE_SECONDS)
    return outcome[0] if outcome else f"not readable within {STATE_SECONDS}s"


__all__ = ["FreezeMeter", "wait_unfrozen"]
