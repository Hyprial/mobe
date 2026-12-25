"""Real child processes and rows that stand for what an earlier daemon left behind.

``terminal`` leads its own session in a pseudo-terminal, like a program of the terminal service. ``background`` leads
its own session on pipes, like claude and codex in 0.5.6. ``beside`` is on pipes in the group of its parent, like pi,
agy and jev; the parent stands for the old daemon. ``stubborn`` ignores the normal stop.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mobe.core.app.processes.orphan.previous import TerminalPrograms
from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.kernel import HarnessLaunchSpec, scoped_process_birth_marker

_READY = "import time; print('ready', flush=True); time.sleep(120)"
_CODE = {
    "background": _READY,
    "stubborn": "import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); " + _READY,
    "terminal": "import fcntl, termios; fcntl.ioctl(0, termios.TIOCSCTTY, 0); " + _READY,
    "beside": (f"import subprocess, sys, time; child = subprocess.Popen([sys.executable, '-c', {_READY!r}], "
               "stdin=subprocess.PIPE, stdout=subprocess.PIPE); child.stdout.readline(); "
               "print('ready', child.pid, flush=True); time.sleep(120)"),
}


class Program:
    def __init__(self, kind: str) -> None:
        self.master = None
        self.child: Any
        if kind == "terminal":
            self.master, slave = os.openpty()
            self.child = subprocess.Popen([sys.executable, "-c", _CODE[kind]], stdin=slave, stdout=slave, stderr=slave,
                                          start_new_session=True)
            os.close(slave)
        else:
            self.child = subprocess.Popen([sys.executable, "-c", _CODE[kind]], stdin=subprocess.PIPE,
                                          stdout=subprocess.PIPE, start_new_session=True)
        self.pid = self.child.pid

    def wait_until_ready(self) -> None:
        words = os.read(self.master, 1024).split() if self.master is not None else self.child.stdout.readline().split()
        assert words[0] == b"ready"
        if self.master is not None:
            assert os.tcgetpgrp(self.master) == os.getsid(self.pid) == self.pid
        if len(words) > 1:
            self.pid = int(words[1])
        self.marker = scoped_process_birth_marker(self.pid)
        assert self.marker

    def alive(self) -> bool:
        if self.pid == self.child.pid:
            return self.child.poll() is None
        state = subprocess.run(["ps", "-o", "state=", "-p", str(self.pid)], capture_output=True, text=True).stdout
        return bool(state.strip()) and not state.strip().startswith("Z")

    def ends_within(self, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while self.alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        return not self.alive()

    def end(self) -> None:
        if self.child.poll() is None:
            os.killpg(self.child.pid, signal.SIGKILL)
        self.child.wait(10)
        if self.master is None:
            self.child.stdin.close()
            self.child.stdout.close()
        else:
            os.close(self.master)


class TerminalService:
    """The terminal service: ``pids`` of its live terminals, or an error instead of an answer."""

    def __init__(self, pids: tuple[int | None, ...] = (), *, answers: bool = True) -> None:
        self.pids, self.answers, self.asked = pids, answers, 0

    def ensure_running(self) -> TerminalService:
        self.asked += 1
        if not self.answers:
            raise RuntimeError("private hc core did not open its socket")
        return self

    def terminal_list(self, *, all: bool) -> tuple[Any, ...]:
        assert all
        return (SimpleNamespace(pid=None, state="finished"),
                *(SimpleNamespace(pid=pid, state="live") for pid in self.pids))


class Home:
    """What the custody authority asks the application, and the authority itself."""

    def __init__(self, folder: Path, actor_host: Any, rows: list[dict[str, Any]], service: TerminalService,
                 *, wanted: str | None = None, in_use: int | None = None, restored: bool = True,
                 deadline: float = 0.0) -> None:
        self.now, self.logged = 1_000_000, []
        self.status: Any = lambda: () if in_use is None else (
            {"id": f"{wanted or 'claude'}:worker", "running": True, "pid": in_use},)
        done = threading.Event()
        if restored:
            done.set()
        specs = () if wanted is None else (HarnessLaunchSpec(wanted, "worker", member="worker"),)
        app = SimpleNamespace(
            _member_terminal_supervisor=service, _restore_done=done, _restore_deadline=deadline,
            _log=self._log,
            _harnesses=SimpleNamespace(status=lambda: self.status()),
            desired_state=SimpleNamespace(load=lambda: SimpleNamespace(harnesses=specs)))
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "orphan-processes.json"
        if rows or not path.exists():
            path.write_text(json.dumps({"schema": "mobe.orphan-processes/v1", "journal_seq": 0, "orphans": rows}))
        self.custody = OrphanProcessAuthority(
            path, identity_reader=scoped_process_birth_marker, clock_ms=lambda: self.now, logger=self._log,
            actor_host=actor_host, terminals=TerminalPrograms(app))

    def _log(self, _level: str, _area: str, event: str, **_fields: object) -> None:
        self.logged.append(event)

    def end_previous(self, harness_id: str = "claude:worker") -> tuple[str, ...]:
        return self.custody.end_previous(harness_id, stopping=lambda: False)


def row(program: Any, harness_id: str = "claude:worker", **changed: Any) -> dict[str, Any]:
    entry = {
        "harness_id": harness_id, "pid": program.pid, "marker": program.marker, "observed": True,
        "first_seen_ms": 1_000_000, "owner_id": "old-daemon", "orphan_since_ms": None, "last_probe_ms": None,
        "gc_attempts": 0, "state": "alive", "detail": None, "unknown_since_ms": None, "last_probe_error": None,
        "probe_failures": 0, "next_probe_ms": None, **changed,
    }
    known = entry["pid"] is not None and entry["marker"] is not None
    return {"orphan_id": f"{harness_id}:{entry['pid']}:{entry['marker']}" if known else f"{harness_id}:unidentified",
            **entry}
