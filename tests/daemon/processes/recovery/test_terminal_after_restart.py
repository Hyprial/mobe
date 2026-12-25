"""Whether maintenance ends a terminal program that the next daemon took back after a stop that failed.

A stop writes a row into ``orphan-processes.json`` before it asks the terminal host to end the program. When the host
does not answer, the stop fails and the row stays, like when the daemon dies in the middle of a stop. The next daemon
reads that row and takes the same program back. Its maintenance round then runs before or after that.

Real: the program, a child that leads its own session in a pseudo-terminal; the row, written by the real failed stop of
the first daemon; both runtimes, their registries and ``collect_orphans``. Stand-ins: the terminal host and connector,
which hand over the same program again. A copy of the state files, taken before the first runtime closes, is what a
crash leaves. The maintenance reads the real rows of the runtime and a saved Agent that is meant to run.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.composition import CorrelatedDomainEvents, HarnessPortClient
from mobe.core.app.processes.orphan.previous import TerminalPrograms
from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.runtime.harness.actor import HarnessRuntimeActor
from mobe.core.runtime.harness.runtime.ports import (
    EnsureHarnessCommand,
    HarnessLaunchProjection,
    RemoveHarnessCommand,
)
from mobe.kernel import (
    HarnessLaunchSpec,
    ProcessLiveness,
    ProcessLivenessState,
    scoped_process_birth_marker,
)
from mobe.kernel.impl.contracts.ports import PortAdmission
from tests.daemon.harnesses.actors.authority.support import _Process, _wait_for
from tests.daemon.processes.recovery.programs import TerminalService

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")
_IN_TERMINAL = "import fcntl, termios, time; fcntl.ioctl(0, termios.TIOCSCTTY, 0); print('ready', flush=True); time.sleep(120)"
_IN_BACKGROUND = "import time; print('ready', flush=True); time.sleep(120)"


class Program:
    def __init__(self, terminal: bool) -> None:
        self.master = None
        if terminal:
            self.master, slave = os.openpty()
            self.child = subprocess.Popen(
                [sys.executable, "-c", _IN_TERMINAL], stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
            os.close(slave)
        else:
            self.child = subprocess.Popen(
                [sys.executable, "-c", _IN_BACKGROUND], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                start_new_session=True)
        self.marker = scoped_process_birth_marker(self.child.pid)

    def wait_until_ready(self) -> None:
        assert self.marker
        if self.master is None:
            assert b"ready" in self.child.stdout.readline()
        else:
            assert b"ready" in os.read(self.master, 1024)
            assert os.tcgetpgrp(self.master) == os.getsid(self.child.pid) == self.child.pid

    def alive(self) -> bool:
        return self.child.poll() is None

    def survives(self, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while self.alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        return self.alive()

    def end(self) -> None:
        if self.alive():
            self.child.kill()
        self.child.wait(10)
        if self.master is None:
            self.child.stdin.close()
            self.child.stdout.close()
        else:
            os.close(self.master)


class TakenProgram(_Process):
    """The handle a connector returns; its stop fails the way it does when the terminal host does not answer."""

    def __init__(self, program: Program) -> None:
        super().__init__()
        self.program = program
        self.pid = program.child.pid

    def liveness(self) -> ProcessLiveness:
        state = ProcessLivenessState.ALIVE if self.program.alive() else ProcessLivenessState.DEAD
        return ProcessLiveness(state, True, self.pid, self.program.marker)

    def stop(self) -> None:
        raise RuntimeError("Cannot verify member terminal before stop")


class Daemon:
    def __init__(self, folder: Path, program: Program, actor_host) -> None:  # type: ignore[no-untyped-def]
        self.launched = 0

        def start(_spec):  # type: ignore[no-untyped-def]
            self.launched += 1
            return TakenProgram(program)

        restored = threading.Event()
        restored.set()
        saved = SimpleNamespace(harnesses=(HarnessLaunchSpec("claude", "worker", False, member="worker"),))
        app = SimpleNamespace(
            _restore_done=restored, _restore_deadline=0.0, _log=lambda *_args, **_fields: None, _harnesses=None,
            desired_state=SimpleNamespace(load=lambda: saved), _member_terminal_supervisor=TerminalService((program.child.pid,)))
        launcher = type("Launcher", (), {"start": staticmethod(start)})()
        self.custody = OrphanProcessAuthority(
            folder / "orphan-processes.json", identity_reader=scoped_process_birth_marker, actor_host=actor_host,
            terminals=TerminalPrograms(app))
        self.runtime = HarnessRuntimeActor(
            launcher, orphan_processes=self.custody, identity_reader=scoped_process_birth_marker,
            event_sink=lambda _event: None, actor_host=actor_host, process_owner_factory=own_process)
        app._harnesses = HarnessPortClient(self.runtime, CorrelatedDomainEvents())

    def take(self) -> None:
        command = EnsureHarnessCommand("take", HarnessLaunchProjection("claude", "worker", False))
        assert self.runtime.submit(command) is PortAdmission.ACCEPTED
        _wait_for(lambda: (row := self.runtime.read_harness("claude:worker")) is not None and row.running)

    def fail_to_stop(self) -> None:
        assert self.runtime.submit(RemoveHarnessCommand("stop", "claude", "worker")) is PortAdmission.ACCEPTED
        _wait_for(lambda: bool(self.custody.status()))

    def close(self) -> None:
        self.runtime.close_runtime(5.0)
        self.custody.close(5.0)


@pytest.fixture
def programs():  # type: ignore[no-untyped-def]
    started: list[Program] = []

    def start(*, terminal: bool) -> Program:
        started.append(Program(terminal))
        started[-1].wait_until_ready()
        return started[-1]

    yield start
    for program in started:
        program.end()


def _after_a_crash(folder: Path, program: Program, actor_host, *, stop_failed: bool) -> Daemon:  # type: ignore[no-untyped-def]
    old = folder / "old"
    old.mkdir()
    first = Daemon(old, program, actor_host)
    try:
        first.take()
        if stop_failed:
            first.fail_to_stop()
        shutil.copytree(old, folder / "new")
    finally:
        first.close()
    assert program.alive()
    second = Daemon(folder / "new", program, actor_host)
    assert [(row["pid"], row["marker"]) for row in second.custody.status()] == (
        [(program.child.pid, program.marker)] if stop_failed else [])
    return second


@pytest.mark.parametrize("stop_failed", [True, False], ids=["stop-failed", "no-stop"])
@pytest.mark.parametrize("order", ["maintenance-first", "taken-back-first"])
def test_a_terminal_that_is_taken_back_keeps_running(tmp_path, actor_host, programs, order, stop_failed):  # type: ignore[no-untyped-def]
    program = programs(terminal=True)
    daemon = _after_a_crash(tmp_path, program, actor_host, stop_failed=stop_failed)
    try:
        if order == "taken-back-first":
            daemon.take()
        daemon.runtime.collect_orphans()
        kept = program.survives(2.0)
        print(f"order={order} stop_failed={stop_failed} program_alive_after_maintenance={kept}")
        assert kept
    finally:
        daemon.close()


def test_maintenance_ends_a_background_program(tmp_path, actor_host, programs):  # type: ignore[no-untyped-def]
    program = programs(terminal=False)
    daemon = _after_a_crash(tmp_path, program, actor_host, stop_failed=True)
    try:
        daemon.runtime.collect_orphans()
        kept = program.survives(5.0)
        print(f"order=maintenance-only background program_alive_after_maintenance={kept}")
        assert not kept
    finally:
        daemon.close()
