"""``agent.stop`` ends a program that only its terminal still shows (#2951).

A saved row can say "stopped" while the program in its terminal is alive.  After a
restart of the daemon such a row is not restored, so the harness runtime holds no
process for it.  The stop then answered success and removed the row, and the program
went on with nobody to look after it.

The row is written as "stopped" directly.  The terminal host is a stand-in that keeps
one terminal, and the program in it is a real process of this test, so "ended" is read
from the process and not from the stand-in.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from mobe.core.runtime.ports import MemberTerminalKey, ObservedTerminal, TerminalEvidence
from mobe.kernel import HarnessLaunchSpec


class _Host:
    """The terminal host after a restart of the daemon: its terminals are still there."""

    def __init__(self) -> None:
        self.rows: tuple[ObservedTerminal, ...] = ()
        self.programs: dict[str, subprocess.Popen[bytes]] = {}
        self.launches: list[dict[str, Any]] = []

    def open(self, key: MemberTerminalKey, launch_id: str | None = None) -> subprocess.Popen[bytes]:
        program = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        ref = f"terminal-{len(self.programs) + 1}"
        self.programs[ref] = program
        self.rows += (ObservedTerminal(
            key, ref, TerminalEvidence.LIVE, "digest", "core", launch_id or uuid4().hex, process_pid=program.pid),)
        return program

    def member_snapshot(self, key: MemberTerminalKey) -> tuple[ObservedTerminal, ...]:
        return self.member_roles_snapshot((key,))

    def member_roles_snapshot(self, keys: Any) -> tuple[ObservedTerminal, ...]:
        return tuple(row for row in self.rows if row.key in keys)

    def core_absent(self) -> bool:
        return False

    def ensure_running(self) -> _Host:
        return self

    def stop_member_terminal(self, observed: ObservedTerminal, *, ended_only: bool = False) -> None:
        program = self.programs[observed.ref]
        if ended_only and program.poll() is None:
            return
        program.kill()
        program.wait(10)
        self.rows = tuple(row for row in self.rows if row.ref != observed.ref)

    def member_status(self, _observed: ObservedTerminal) -> None:
        return None

    def observe_existing_member(self, observed: ObservedTerminal) -> None:
        assert observed in self.rows

    def ensure_running_and_run_terminal(self, _argv: Any, **launch: Any) -> SimpleNamespace:
        self.launches.append(launch)
        self.open(MemberTerminalKey(launch["agent_id"], launch["member"], launch["role"]), launch["launch_id"].hex)
        return SimpleNamespace(address=self.rows[-1].ref)

    def close_for_daemon_shutdown(self, *_: Any, **__: Any) -> None:
        """The terminals outlive the daemon."""


@pytest.fixture
def host(app) -> Iterator[_Host]:
    host = _Host()
    app._member_terminal_supervisor = host
    yield host
    for program in host.programs.values():
        if program.poll() is None:
            program.kill()
        program.wait(10)


def _never(spec: HarnessLaunchSpec) -> Any:
    raise AssertionError(f"a stop started {spec.harness}:{spec.name}")


@pytest.mark.parametrize("harness", ["claude", "pi"])
def test_a_stop_ends_the_program_of_a_row_saved_as_stopped(app, host, lifecycle_host, tmp_path, harness) -> None:
    lifecycle_host(_never)
    agent = app.agents.create("writer")
    app.desired_state.upsert_harness(HarnessLaunchSpec(
        harness, agent.actor, False, member="editor", cwd=str(tmp_path), status="stopped"))
    program = host.open(MemberTerminalKey(agent.agent_id, "editor", "tui"))
    row, = app.desired_state.load().harnesses
    held = app._harnesses.actor.read_harness(f"{harness}:editor")

    answer = app.handle("agent.stop", {"name": "writer"})

    seen = SimpleNamespace(
        row=row.status, held=held, answer=answer, alive=program.poll() is None,
        terminals=len(host.rows), rows_left=len(app.desired_state.load().harnesses))
    print("MEASURED", seen)
    assert (seen.row, seen.held) == ("stopped", None), seen
    assert answer["ok"] and answer["removed"] == [f"{harness}:writer"], seen
    assert not seen.alive and not seen.terminals, seen
    assert not seen.rows_left, seen
