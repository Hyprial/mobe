"""Make a hung shutdown leave its own evidence behind.

On 2026-08-30 the daemon completed its teardown — fifty-three registrations
closed, lock released, ``daemon.json`` handed to the replacement — and then did
not exit.  It stayed alive nine hours holding a hundred and six descendants that
blocked the replacement's bootstrap.  Nobody knows which thread was blocking,
because by the time anyone looked the only way to find out was to catch the next
occurrence with a debugger attached, and ``autoupdate`` runs twice a day.

⚠️ This module fixes nothing.  It only removes the requirement that a person be
present and prepared at the moment it happens.

**Why every thread, not only the non-daemon ones.**  The obvious version prints
non-daemon threads, since those are what ``threading._shutdown`` joins.  It
would have missed the strongest candidate found so far: ``anyio``'s socket
selector registers ``_stop`` through ``threading._register_atexit`` and then
joins **without a timeout** — that runs *before* ``_shutdown``, at a point where
every thread this codebase starts is still a daemon thread.  So a non-daemon
filter would print an empty-looking list during exactly the stall it was added
to explain.

⇒ Dump everything and let the reader classify. A dump that can only confirm one
of the two mechanisms cannot distinguish them, and telling them apart is the
whole reason for dumping.
"""

from __future__ import annotations

import _thread
import faulthandler
import os
import queue
import signal
import sys
import threading
import time
from contextlib import suppress

#: How long teardown may take before the stall is assumed real.  Deliberately
#: well past a healthy close (which is sub-second) and past the CLI's own ten
#: second teardown receipt, so a slow-but-finishing shutdown never dumps.
STALL_SECONDS = 30.0

_ENV_DISABLE = "MOBE_NO_SHUTDOWN_STALL_DUMP"

EXIT_GRACE_SECONDS = 5.0

_set_timer = getattr(signal, "setitimer", None)
_REAL_TIME = getattr(signal, "ITIMER_REAL", 0)


def guarantee_exit(code: int) -> None:
    """End this process soon, whatever the caller's diagnostics do next.

    The exit backstop calls this before it logs and dumps.  Normally it leaves
    by itself long before ``EXIT_GRACE_SECONDS``; this is for a diagnostic that
    never returns.  Two timers, because one cannot cover both cases:

    - A raw thread calls ``os._exit(code)``.  It is not a ``threading.Thread``,
      so it needs none of that module's locks and stays out of the thread
      inventory the backstop logs.
    - ``faulthandler`` keeps the interpreter lock while its write blocks, and
      then no Python thread runs.  One second later the operating system's
      timer ends the process by SIGALRM, which this codebase does not handle.
      The exit code is lost, the exit is not.  Windows has no such timer, so a
      dump that blocks inside its write can still hold the process there.

    ``faulthandler.dump_traceback_later`` could also exit, but it has a single
    slot, which ``arm_shutdown_stall_dump`` uses.
    """

    grace = EXIT_GRACE_SECONDS

    def leave_after_grace() -> None:
        time.sleep(grace)
        os._exit(code)

    with suppress(BaseException):
        _thread.start_new_thread(leave_after_grace, ())
    if _set_timer is not None:
        with suppress(BaseException):
            _set_timer(_REAL_TIME, grace + 1.0)


def arm_shutdown_stall_dump(
    *, seconds: float = STALL_SECONDS, stream: object | None = None
) -> bool:
    """Arm a one-shot traceback dump that fires only if exit stalls.

    Returns whether it was armed.  ``faulthandler.dump_traceback_later`` runs a
    watchdog that prints **every** thread's stack and then lets the process
    continue; if the interpreter exits first the timer simply never fires, so a
    healthy shutdown produces nothing at all.

    ⚠️ Deliberately never raises. This is diagnostic scaffolding on the shutdown
    path, and the shutdown path is where this month's outage lived — a failure
    to arm a diagnostic must never become a failure to shut down.
    """

    if os.environ.get(_ENV_DISABLE):
        return False
    try:
        target = stream if stream is not None else sys.stderr
        faulthandler.dump_traceback_later(
            seconds,
            repeat=False,
            file=target,  # type: ignore[arg-type]
            exit=False,
        )
    except BaseException:
        return False
    return True


#: Where a forced exit leaves its stacks.  A fixed name under the state dir,
#: deliberately **not** stderr: a production daemon's stderr is a per-launch
#: capture file, and the next launch replaces it -- see ``dump_live_threads``.
STALL_DUMP_FILENAME = "shutdown-stall.log"


def stall_dump_path(state_dir: object) -> object:
    """The stall dump's location, so callers and tests agree on one name."""

    from pathlib import Path

    return Path(str(state_dir)) / STALL_DUMP_FILENAME


def dump_live_threads(
    *, stream: object | None = None, path: object | None = None
) -> bool:
    """Print every thread's stack **now**, rather than on a timer.

    The armed watchdog above covers ``_close()`` itself hanging.  This covers
    the other case, and it is the one production actually shows: ``_close()``
    returns, the interpreter then parks on a join, and the exit backstop forces
    the process out fifteen seconds later.  A timer set for thirty never
    reaches that -- the process is already gone -- so the two need two separate
    triggers, and neither is a substitute for the other.

    ⚠️ Taking the evidence at the moment the backstop fires is what removes the
    timing assumption entirely.  That moment is, by definition, "teardown
    finished and the process is still here", which is precisely the state worth
    photographing.  Racing a second timer against the backstop's fifteen
    seconds would put two unrelated constants in two files in a relationship
    nothing asserts -- and when they drift, the tool goes quiet rather than
    wrong, which is the failure nobody notices.

    ⚠️ ``path`` exists because stderr is the wrong place, and the way it is
    wrong is worth stating.  A production daemon's stderr points at a
    **per-launch** capture file: ``cli._daemon_launch_capture`` creates a new
    inode for every start and moves the stable name onto it.  The stall this
    dumps for happens *during a restart* -- so the very next launch, seconds
    later, replaces the file the stacks were just written into.  On 2026-08-30
    a real forced exit wrote one hundred and ninety-one thread stacks and by
    the time anyone looked the file held fifty-three bytes of the next launch's
    marker.  The diagnostic reached the scene, recorded everything, and the
    record was erased by the event that made it necessary.

    So the stacks go to a fixed name of our own, flushed and fsynced because
    ``os._exit`` follows within milliseconds and would drop a buffer.

    Never raises, for the same reason as ``arm_shutdown_stall_dump``.
    """

    try:
        if path is not None:
            with open(str(path), "a", encoding="utf-8") as handle:
                handle.write(
                    f"\n===== source=backstop durable=yes pid={os.getpid()} "
                    f"threads={threading.active_count()} =====\n"
                )
                handle.flush()
                faulthandler.dump_traceback(file=handle, all_threads=True)
                handle.flush()
                os.fsync(handle.fileno())
            return True
        target = stream if stream is not None else sys.stderr
        faulthandler.dump_traceback(file=target, all_threads=True)  # type: ignore[arg-type]
    except BaseException:
        return False
    return True


#: Asking for a dump from outside, at any moment.  `SIGUSR1` because nothing
#: in this codebase uses it (`SIGINT`, `SIGTERM`, `SIGHUP` and `SIGKILL` are
#: taken, and `_FORWARDED_SIGNALS` passes the first three down to harness
#: children -- `SIGUSR1` reaches only the daemon).  `SIGUSR2` is left free for
#: the reload-style convention.
STALL_DUMP_SIGNAL = getattr(signal, "SIGUSR1", None)

STALL_DUMP_THREAD_NAME = "mobe-stall-dump"

_dump_requests: queue.SimpleQueue[None] = queue.SimpleQueue()
_dump_path: object | None = None
_dump_thread: threading.Thread | None = None
_dump_thread_lock = threading.Lock()
_DUMP_IDLE_POLL_S = 60.0


def register_stall_signal(
    *, path: object, signum: int | None = None
) -> object | None:
    """Let anything ask this process for its stacks, with no privileges.

    The timer covers "it hung for thirty seconds"; this covers "tell me right
    now" -- a health check, CI, or a person, at any moment, without waiting for
    a stall and without `sudo`.  That last part is the point: reading another
    process's memory with `py-spy` needs `task_for_pid`, which is an OS
    privilege gate and is unaffected by how py-spy was installed.  Having the
    process print its own stacks is what removes the human from the loop.

    Returns the dump thread, or ``None`` when nothing was armed.

    ⚠️ The signal handler only asks; it never walks a frame (KP-236).  Until
    2026-12-07 this registered ``faulthandler`` on the signal, which walks every
    other thread's frames in C inside the handler without the GIL, while those
    threads create, leave and rewrite frames.  Under load that segfaulted: three
    of three profiling runs that sent SIGUSR1 every 0.1 s killed an isolated
    daemon, and a process with 64 busy threads died within 300 signals at one
    every 10 ms, while the same process with only a Python handler survived.
    The daemon's own startup log tells operators to send this signal, so the
    diagnostic was one command away from killing the service it diagnoses.

    So the handler puts a token on a ``queue.SimpleQueue`` and returns, and a
    dedicated daemon thread named ``STALL_DUMP_THREAD_NAME`` takes the token
    and writes every thread with ``sys._current_frames()`` while holding the
    GIL.  ``SimpleQueue.put`` is documented as reentrant, which is why it and
    not ``threading.Event`` carries the request: Python handlers run between
    bytecodes on the main thread and can nest, and an ``Event.set`` interrupted
    by a second ``Event.set`` would deadlock on the event's own lock.  Tokens
    that queue up during a dump are collapsed into one more dump.

    ⚠️ What this gives up: ``faulthandler`` could write from a wedged
    interpreter, one that never returns to bytecode.  A Python handler runs
    only when the main thread next executes bytecode, and the dump thread
    needs the GIL.  The stall timer and the exit backstop above still use
    ``faulthandler``; they fire once, on a stalled shutdown, not on demand.

    ⚠️ What this deliberately does **not** promise is durability.  There is no
    ``fsync``, unlike the backstop path, which is a normal call site moments
    before ``os._exit``.  Both write to the same file; only one of them can
    promise the bytes survived a crash.  The header line records which wrote
    each block, because a reader who cannot tell them apart will treat the
    weaker one as if it were the stronger.

    Registering again only changes the path; one thread serves every
    registration, and no file stays open between dumps.

    Never raises: it is armed on the startup path, and a diagnostic that fails
    to arm must not become a daemon that fails to start.
    """

    global _dump_path

    target = STALL_DUMP_SIGNAL if signum is None else signum
    if target is None:
        return None
    try:
        with open(str(path), "a", encoding="utf-8") as handle:
            handle.write(
                f"\n===== source=signal durable=no pid={os.getpid()} "
                f"armed on signal {target} =====\n"
            )
        _dump_path = path
        worker = _ensure_dump_thread()
        signal.signal(target, _request_dump)
    except BaseException:
        return None
    return worker


def _request_dump(_signum: int, _frame: object) -> None:
    _dump_requests.put(None)


def _ensure_dump_thread() -> threading.Thread:
    global _dump_thread

    with _dump_thread_lock:
        if _dump_thread is None or not _dump_thread.is_alive():
            _dump_thread = threading.Thread(
                target=_serve_dump_requests, name=STALL_DUMP_THREAD_NAME, daemon=True
            )
            _dump_thread.start()
        return _dump_thread


def _serve_dump_requests() -> None:
    while True:
        try:
            _dump_requests.get(timeout=_DUMP_IDLE_POLL_S)
        except queue.Empty:
            continue
        try:
            while True:
                _dump_requests.get_nowait()
        except queue.Empty:
            pass
        path = _dump_path
        if path is not None:
            write_all_thread_stacks(path)


#: Frames kept per thread in the full dump; deeper stacks are cut, not slowed.
_FULL_DUMP_MAX_DEPTH = 120


def write_all_thread_stacks(path: object) -> int:
    """Append every thread's stack, named, with no thread-count limit.

    No source lookup (no file I/O, no linecache) and a depth cap per thread,
    so the time spent holding the GIL stays bounded however many threads run.

    Returns the number of threads written (0 on failure). Never raises.
    """

    try:
        names = {thread.ident: thread.name for thread in threading.enumerate()}
        frames = sys._current_frames()
        parts = [
            f"\n===== source=signal-full durable=no pid={os.getpid()} "
            f"threads={len(frames)} =====\n"
        ]
        for ident, frame in sorted(frames.items()):
            parts.append(f"Thread {ident:#x} [{names.get(ident, '?')}] (most recent first):\n")
            depth = 0
            while frame is not None and depth < _FULL_DUMP_MAX_DEPTH:
                code = frame.f_code
                parts.append(f'  File "{code.co_filename}", line {frame.f_lineno} in {code.co_name}\n')
                frame = frame.f_back
                depth += 1
        with open(str(path), "a", encoding="utf-8") as handle:
            handle.write("".join(parts))
        return len(frames)
    except BaseException:
        return 0


def cancel_shutdown_stall_dump() -> None:
    """Disarm the watchdog; safe to call when it was never armed."""

    try:
        faulthandler.cancel_dump_traceback_later()
    except BaseException:
        pass


def live_thread_summary() -> tuple[str, ...]:
    """One line per living thread, non-daemon ones marked.

    The dump above is the primary evidence; this is the readable index beside
    it, because a traceback of two hundred threads is not something an operator
    reads at three in the morning. ⚠️ It marks rather than filters, for the same
    reason the dump is unfiltered.
    """

    rows: list[str] = []
    for thread in threading.enumerate():
        kind = "daemon" if thread.daemon else "NON-DAEMON"
        rows.append(f"{kind:>10}  {thread.name}  alive={thread.is_alive()}")
    return tuple(sorted(rows))
