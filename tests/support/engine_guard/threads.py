"""Bounded, anonymous Python thread reports for slow engine closes (#1923).

The closing and main threads get separate space before any other stacks. An
idle effect worker is in stdlib Condition.wait under _take_request, directly
or via TurnGuard's wrapper. Its stack is shown last: a notified worker trying
to reacquire the condition can look idle, but its stack identifies where it
is waiting.
"""

from __future__ import annotations

import sys
import threading
from collections import Counter
from pathlib import Path
from types import FrameType

REPORT_BYTES = 32 * 1024
TRUNCATED = b"[thread report truncated]\n"
_THREADING_FILE = threading.__file__
_TURN_GUARD_FILE = str(Path(__file__).parent.parent / "turn_guard" / "__init__.py")
Stack = tuple[tuple[str, int | None, str], ...]


def _stack(frame: FrameType | None) -> Stack:
    found = []
    while frame is not None:
        found.append((frame.f_code.co_filename.replace("\\", "/"), frame.f_lineno, frame.f_code.co_name))
        frame = frame.f_back
    return tuple(found)


def _idle(frame: FrameType) -> bool:
    """Identify the live stdlib frame even when the class method is patched."""

    code = frame.f_code
    if code.co_filename != _THREADING_FILE or code.co_qualname != "Condition.wait":
        return False
    caller = frame.f_back
    if (
        caller is not None
        and caller.f_code.co_filename == _TURN_GUARD_FILE
        and caller.f_code.co_qualname == "TurnGuard.install.<locals>.condition_wait.<locals>.wait"
    ):
        caller = caller.f_back
    return (
        caller is not None
        and caller.f_code.co_qualname == "EffectLane._take_request"
        and caller.f_code.co_filename.replace("\\", "/").endswith("/core/engine/effects.py")
    )


def _append_stack(report: bytearray, stack: Stack, role: str, count: int, limit: int) -> bool:
    """Append complete lines within this stack's budget and flag any omission."""

    label = "thread" if count == 1 else "threads"
    heading = f"Thread {role} ({count} {label})\n".encode()
    if len(report) + len(heading) > limit:
        return True
    report.extend(heading)
    for path, line, name in stack:
        entry = f'  File "{path}", line {line} in {name}\n'.encode(errors="replace")
        if len(report) + len(entry) > limit:
            return True
        report.extend(entry)
    return False


def describe_threads(closing: int | None, header: str = "") -> bytes:
    """Print closure priorities and aggregate other threads by equal stacks."""

    frames = sys._current_frames()
    frames.pop(threading.get_ident(), None)
    total = len(frames)
    priority = []
    for role, ident in (("closing", closing), ("main", threading.main_thread().ident)):
        if ident in frames:
            priority.append((role, _stack(frames.pop(ident))))
    idle: Counter[Stack] = Counter()
    others: Counter[Stack] = Counter()
    for frame in frames.values():
        group = idle if _idle(frame) else others
        group[_stack(frame)] += 1

    prefix = header.encode(errors="replace")
    truncated = len(prefix) > 1024
    if truncated:
        prefix = prefix[:1024].decode(errors="ignore").encode() + b"\n"
    report = bytearray(prefix)
    report.extend(f"{total} threads, {idle.total()} of them idle\n".encode())
    limit = REPORT_BYTES - len(TRUNCATED)
    for index, (role, stack) in enumerate(priority):
        share = (limit - len(report)) // (len(priority) - index)
        truncated |= _append_stack(report, stack, role, 1, len(report) + share)
    for role, groups in (("other", others), ("idle", idle)):
        if any(_append_stack(report, stack, role, count, limit) for stack, count in groups.items()):
            truncated = True
            break
    if truncated:
        report.extend(TRUNCATED)
    return bytes(report)
