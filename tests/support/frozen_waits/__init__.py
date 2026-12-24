"""A bounded wait that does not charge the time the process stood still (#2866).

Decision record (file header; no inline comments by repository rule):
- A collection of a large test process holds the interpreter for a second or
  more. No thread runs in that time, so a wall-clock deadline can pass before
  the awaited work had a chance to start. The deadline here moves by the time
  the waiting thread itself could not poll; the work keeps its full budget of
  running time, and the budget is not longer than before.
- Only one poll step longer than ``FROZEN_STEP`` moves the deadline. Shorter
  delays are ordinary scheduling and are charged. ``FROZEN_CREDIT`` bounds the
  total, so a wait always ends.
- The whole step is measured, the predicate included: the waiting thread's own
  allocations can start the collection. A predicate therefore must not block.
- The predicate is asked after every sleep, before the deadline is looked at.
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
STATE_SECONDS = 2.0


def wait_unfrozen(
    predicate: Callable[[], bool],
    *,
    timeout: float,
    description: str,
    state: Callable[[], object] | None = None,
    interval: float = 0.005,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], object] = time.sleep,
) -> None:
    """Wait until ``predicate`` holds, for ``timeout`` seconds of running time."""

    started = step = clock()
    credit = 0.0
    while not predicate():
        now = clock()
        if now - step > FROZEN_STEP:
            credit = min(FROZEN_CREDIT, credit + now - step)
        step = now
        if now - started - credit >= timeout:
            raise AssertionError(_report(description, timeout, now - started, credit, state))
        sleep(interval)


def _report(
    description: str, timeout: float, elapsed: float, credit: float, state: Callable[[], object] | None
) -> str:
    lines = [
        f"timed out waiting for {description}",
        f"limit {timeout:.1f}s, elapsed {elapsed:.3f}s, of which frozen {credit:.3f}s",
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


__all__ = ["wait_unfrozen"]
