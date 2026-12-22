"""Every thread's Python stack, with the ones that matter first (#1923).

Decision (2026-12-22, #1923): ``faulthandler`` writes at most 100 threads, newest
first.  When a close used up its 30 seconds, 99 of the 100 were idle effect
workers, and neither the closing thread nor the main thread was shown.
``sys._current_frames`` has no such limit.  The closing thread comes first, then
the main thread, then every other busy one; equal stacks are written once.  A
worker that waits for its next request is only counted, under its name without
the digits.
"""

from __future__ import annotations

import re
import sys
import threading
from collections import Counter
from types import FrameType

IDLE = {
    ("core/engine/effects.py", "_take_request"),
    ("concurrent/futures/thread.py", "_worker"),
}
WAITING = ("/threading.py", "/queue.py")


def _stack(frame: FrameType | None) -> tuple[tuple[str, int | None, str], ...]:
    found = []
    while frame is not None:
        found.append((frame.f_code.co_filename.replace("\\", "/"), frame.f_lineno, frame.f_code.co_name))
        frame = frame.f_back
    return tuple(found)


def _idle_at(stack: tuple[tuple[str, int | None, str], ...]) -> str | None:
    """Where a worker waits for work, or None for a thread that does something."""

    for path, _line, name in stack:
        if path.endswith(WAITING):
            continue
        return next((f"{end}:{at}" for end, at in IDLE if path.endswith("/" + end) and name == at), None)
    return None


def describe_threads(closing: int | None) -> str:
    """Name and show all threads but the caller's; ``closing`` is the ident of the closing one."""

    names = {thread.ident: thread.name for thread in threading.enumerate()}
    main, own = threading.main_thread().ident, threading.get_ident()
    stacks = {ident: _stack(frame) for ident, frame in sys._current_frames().items() if ident != own}
    first = [ident for ident in dict.fromkeys((closing, main)) if ident in stacks]
    idle: Counter[str] = Counter()
    groups: dict[tuple, list[str]] = {}
    for ident in first + sorted(stacks.keys() - set(first)):
        name, stack = names.get(ident, "unnamed"), stacks[ident]
        place = None if ident in first else _idle_at(stack)
        if place is not None:
            idle[f"{re.sub(r'[0-9]+', '#', name)} in {place}"] += 1
            continue
        role = "closing thread " if ident == closing else "main thread " if ident == main else ""
        groups.setdefault((ident if role else None, stack), []).append(f"{role}{name}")
    lines = [f"{len(stacks)} threads, {sum(idle.values())} of them idle"]
    for (_ident, stack), members in groups.items():
        lines.append(f"Thread {', '.join(members)} (most recent call first):")
        lines += [f'  File "{path}", line {line} in {name}' for path, line, name in stack]
    lines += [f"Idle: {count} x {what}" for what, count in idle.most_common()]
    return "\n".join(lines) + "\n"
