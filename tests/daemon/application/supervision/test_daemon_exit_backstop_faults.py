"""A fault in the backstop's own diagnostics must not keep the process alive (#1836).

Between the deadline and ``os._exit`` the backstop logs, dumps the stacks and
flushes stderr.  Each case breaks one of these steps in a child process that is
already stuck, and then looks at the process, not at a return value.

``dump-write-blocks`` is the hard one: ``faulthandler`` keeps the interpreter
lock while its write blocks, so no Python thread can run any more.  Only the
operating system's timer ends that process, by SIGALRM and not by code 75.

The children get 60 s because their start-up is slow on a busy runner; an exit
that depends on the fault clearing never comes at all.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

_EXIT_CODE_STUCK = 75
_CHILD_LIMIT = 60.0

_PROGRAM = textwrap.dedent(
    """
    import os, sys, threading
    import mobe.core.app.application.shutdown as shutdown
    import mobe.core.app.processes.shutdown_stall as stall

    fault, state = sys.argv[1], sys.argv[2]
    stall.EXIT_GRACE_SECONDS = 1.0
    dump = os.path.join(state, "shutdown-stall.log")

    def parked():
        threading.Event().wait()

    def broken(*args, **kwargs):
        raise RuntimeError(fault)

    class Stub(shutdown._ShutdownMixin):
        _owns_process_exit = True
        state_dir = state

        def _log_trace(self, level, event, **fields):
            if fault == "log-raises":
                broken()
            if fault == "log-blocks":
                parked()
            with open(os.path.join(state, "logged"), "w") as out:
                out.write(repr(fields["threads"]))

    for _ in range(80 if fault == "dump-write-blocks" else 1):
        threading.Thread(target=parked, name="unjoinable").start()
    if fault == "summary-raises":
        shutdown.live_thread_summary = broken
    if fault == "summary-blocks":
        shutdown.live_thread_summary = parked
    if fault in ("dump-open-blocks", "dump-write-blocks"):
        os.mkfifo(dump)
    if fault == "dump-write-blocks":
        pipe = os.open(dump, os.O_RDWR | os.O_NONBLOCK)
        try:
            while True:
                os.write(pipe, b"x" * 512)
        except BlockingIOError:
            os.read(pipe, 8192)
    if fault == "stderr-none":
        sys.stderr = None
    if fault == "stderr-closed":
        sys.stderr.close()
    if fault == "stderr-reader-gone":
        reader, writer = os.pipe()
        os.close(reader)
        sys.stderr = open(writer, "w", buffering=1)
        sys.stderr.write("unfinished line")
    Stub()._arm_exit_backstop(0.3)
    """
)


def _exit_code(fault: str, state: Path) -> int | None:
    child = subprocess.Popen(
        [sys.executable, "-c", _PROGRAM, fault, str(state)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        return child.wait(_CHILD_LIMIT)
    except subprocess.TimeoutExpired:
        return None
    finally:
        child.kill()
        child.wait()


@pytest.mark.parametrize("fault", ["summary-blocks", "log-blocks", "dump-open-blocks"])
def test_a_blocked_diagnostic_does_not_block_the_exit(fault: str, tmp_path: Path) -> None:
    if fault == "dump-open-blocks" and not hasattr(os, "mkfifo"):
        pytest.skip("needs a named pipe")
    assert _exit_code(fault, tmp_path) == _EXIT_CODE_STUCK


@pytest.mark.parametrize(
    "fault",
    ["none", "summary-raises", "log-raises", "stderr-none", "stderr-closed", "stderr-reader-gone"],
)
def test_a_failing_diagnostic_does_not_cost_the_others(fault: str, tmp_path: Path) -> None:
    assert _exit_code(fault, tmp_path) == _EXIT_CODE_STUCK
    assert "in parked" in (tmp_path / "shutdown-stall.log").read_text(encoding="utf-8")
    logged = tmp_path / "logged"
    assert logged.exists() is (fault != "log-raises")
    if fault not in ("log-raises", "summary-raises"):
        assert "unjoinable" in logged.read_text(encoding="utf-8")
        assert "last-resort" not in logged.read_text(encoding="utf-8")


@pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="needs an operating system timer")
def test_a_dump_that_blocks_with_the_interpreter_lock_still_ends(tmp_path: Path) -> None:
    assert _exit_code("dump-write-blocks", tmp_path) == -signal.SIGALRM


def test_a_replaced_deadline_does_not_start_the_last_resort() -> None:
    program = textwrap.dedent(
        """
        import threading, time
        import mobe.core.app.application.shutdown as shutdown
        import mobe.core.app.processes.shutdown_stall as stall

        stall.EXIT_GRACE_SECONDS = 0.2

        class Stub(shutdown._ShutdownMixin):
            _owns_process_exit = True
            state_dir = None
            def _log_trace(self, *args, **kwargs):
                print("FORCED", flush=True)

        stub = Stub()
        stub._arm_exit_backstop(0.2)
        stub._arm_exit_backstop(4.0)
        time.sleep(2.5)
        print("PAST_BOTH_OLD_LIMITS", flush=True)
        threading.Event().wait()
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, timeout=_CHILD_LIMIT,
    )
    assert result.returncode == _EXIT_CODE_STUCK, result.stderr
    assert result.stdout.split() == ["PAST_BOTH_OLD_LIMITS", "FORCED"]
