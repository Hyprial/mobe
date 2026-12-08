"""Asking a busy process for its stacks must not be able to kill it (KP-236).

The daemon's startup log tells operators to send SIGUSR1 for a stack dump. On
2026-12-07 three of three profiling runs that did exactly that, every tenth of
a second against an isolated daemon, ended in a segfault. The dump was taken by
``faulthandler.register``, which walks every other thread's frames in C inside
the signal handler, without the GIL, while those threads are creating, leaving
and rewriting frames. These tests run the product's own ``register_stall_signal``
in a child process so a crash takes only the child.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

_CHURN = textwrap.dedent(
    """
    import sys, threading
    from mobe.core.app.processes.shutdown_stall import register_stall_signal

    assert register_stall_signal(path=sys.argv[1]) is not None
    stop = threading.Event()

    def deep(depth):
        return 0 if depth == 0 else 1 + deep(depth - 1)

    def churn():
        while not stop.is_set():
            deep(30)

    def spawn():
        while not stop.is_set():
            child = threading.Thread(target=deep, args=(20,))
            child.start()
            child.join()

    workers = [threading.Thread(target=churn, daemon=True) for _ in range(16)]
    workers += [threading.Thread(target=spawn, daemon=True) for _ in range(48)]
    for worker in workers:
        worker.start()
    print("ready", flush=True)
    sys.stdin.readline()
    stop.set()
    for worker in workers:
        worker.join(timeout=10)
    print("survived", flush=True)
    """
).strip()


def _wait_for(path: Path, needle: str, *, seconds: float = 15.0) -> str:
    deadline = time.monotonic() + seconds
    text = ""
    while time.monotonic() < deadline:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        if needle in text:
            return text
        time.sleep(0.05)
    return text


@pytest.mark.posix_only("SIGUSR1")
def test_a_busy_process_survives_a_burst_of_dump_signals(tmp_path: Path) -> None:
    """Sixty-four threads, half of them starting and ending threads, and a signal every 5 ms.

    Before the fix this layout crashed 3/3 times within 300 signals. The
    same layout and rate with only a Python-level handler survived 3/3 times,
    so the load itself is not what kills the process.
    """

    dump = tmp_path / "stall.log"
    child = subprocess.Popen(
        [sys.executable, "-c", _CHURN, str(dump)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout is not None and child.stdin is not None
        assert child.stdout.readline().strip() == "ready", (
            child.stderr.read() if child.stderr else ""
        )
        sent = 0
        deadline = time.monotonic() + 6.0
        while sent < 600 and time.monotonic() < deadline and child.poll() is None:
            os.kill(child.pid, signal.SIGUSR1)
            sent += 1
            time.sleep(0.005)
        if child.poll() is None:
            child.stdin.write("stop\n")
            child.stdin.flush()
        stdout, stderr = child.communicate(timeout=60)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()

    assert child.returncode == 0, (
        f"the process died after {sent} dump signals with return code "
        f"{child.returncode}; a request for evidence must not be fatal: {stderr[-800:]!r}"
    )
    assert "survived" in stdout
    text = dump.read_text(encoding="utf-8")
    assert "source=signal-full" in text, (
        f"the process survived {sent} signals but wrote no full dump: {text[:400]!r}"
    )


@pytest.mark.posix_only("SIGUSR1")
def test_the_dump_is_written_by_a_dedicated_thread_not_the_signal_handler(
    tmp_path: Path,
) -> None:
    """The signal handler only asks; a named thread does the walking, under the GIL.

    A dump taken inside the handler runs wherever the signal lands, which is
    the main thread at an arbitrary bytecode boundary. A dedicated thread
    keeps the handler trivial and lets a long dump of hundreds of threads
    proceed without stalling whatever the main thread was doing.
    """

    dump = tmp_path / "stall.log"
    program = textwrap.dedent(
        f"""
        import os, signal, threading, time
        from mobe.core.app.processes.shutdown_stall import register_stall_signal

        assert register_stall_signal(path={str(dump)!r}) is not None
        os.kill(os.getpid(), signal.SIGUSR1)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if os.path.exists({str(dump)!r}) and "source=signal-full" in open({str(dump)!r}).read():
                break
            time.sleep(0.05)
        """
    ).strip()
    result = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, timeout=60
    )

    assert result.returncode == 0, result.stderr[-800:]
    text = _wait_for(dump, "source=signal-full")
    full = text.split("source=signal-full", 1)[1]
    blocks = {}
    for block in full.split("\nThread 0x")[1:]:
        name = block.split("[", 1)[1].split("]", 1)[0]
        blocks[name] = block
    assert "MainThread" in blocks, sorted(blocks)
    assert "write_all_thread_stacks" not in blocks["MainThread"], (
        "the main thread was inside the dump when it was taken, so the dump ran "
        f"in the signal handler: {blocks['MainThread'][:600]!r}"
    )
    dumpers = [
        name for name, block in blocks.items() if "in write_all_thread_stacks" in block
    ]
    assert dumpers == ["mobe-stall-dump"], (
        f"expected exactly the dedicated dump thread to be writing, found {dumpers}"
    )


@pytest.mark.posix_only("SIGUSR1")
def test_the_dump_signal_is_not_handed_to_faulthandler() -> None:
    """``faulthandler.register`` is the crash; it must not be armed on this signal.

    ``faulthandler.unregister`` returns whether a handler had been registered.
    """

    program = textwrap.dedent(
        """
        import faulthandler, signal, sys, tempfile
        from mobe.core.app.processes.shutdown_stall import register_stall_signal

        with tempfile.TemporaryDirectory() as directory:
            assert register_stall_signal(path=directory + "/stall.log") is not None
            print(faulthandler.unregister(signal.SIGUSR1))
        """
    ).strip()
    result = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, timeout=60
    )

    assert result.returncode == 0, result.stderr[-800:]
    assert result.stdout.strip() == "False", (
        "SIGUSR1 is registered with faulthandler, whose C-level all-thread walk "
        "inside the signal handler is what crashed the daemon (KP-236)"
    )
