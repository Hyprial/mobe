"""What a named member of an Agent looks like after its daemon was restarted.

The daemon, its stored rows, its routes, the harness runtime, the restore round
and the maintenance timer are the real ones.  Only the terminal host is a
stand-in: it speaks hc's protocol, can stay silent, and every "program" in it is
a real idle process, because the daemon checks the process of a terminal.
Nothing runs Claude; the host only records the command it was asked to start.

- A silent host closes each connection without an answer, like a core that hangs
  or is just being replaced.  ``host.silent = False`` lets it answer.  No test
  calls a start, a stop or a restore by hand after that.
- Every case prints one ``MEASURED`` line (use ``-rA`` to see it in a pass).
- Whether the address of a member whose program ended by itself stays published
  is only measured: the hc-only design (4.2) keeps such an Agent online so that a
  message can wake it.
- The file uses only names that exist before and after the removal of headless
  mode, so the same file measures both.  ``member-report.sha256`` is read by the
  older connector only.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.app.terminals.client.rpc import HcClient
from mobe.core.app.terminals.members import _active_members
from mobe.core.app.terminals.supervisor.naming import member_terminal_labels, member_terminal_name
from mobe.core.app.terminals.supervisor.supervisor import PrivateCoreSupervisor
from mobe.kernel import HarnessLaunchSpec, hc_core_socket_path, write_private_file_atomic
from tests.daemon.terminals.fake_hc.server import FakeHcServer
from tests.daemon.terminals.supervisor.test_supervisor_lifecycle import _lock
from tests.support.runtime.environment import UNIT_USER_ID

RESTORE_SECONDS = 80
LATER_SECONDS = 15
SETTLE_SECONDS = 2


class _Host(FakeHcServer):
    def __init__(self, endpoint: Path, programs: list[subprocess.Popen]) -> None:
        self.silent = False
        self.programs = programs
        super().__init__(endpoint)

    def _client_loop(self, stream) -> None:
        if self.silent:
            stream.close()
            return
        super()._client_loop(stream)

    def _terminal_run(self, params):
        program = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        self.programs.append(program)
        self._next_pid = program.pid
        return super()._terminal_run(params)


class _World:
    def __init__(self, home: Path, member: str) -> None:
        self.member = member
        self.session = str(uuid4())
        self.programs: list[subprocess.Popen] = []
        self.host: _Host | None = None
        self.first_launch: str | None = None
        self.terminal: str | None = None
        self.events: list[tuple[str, dict]] = []
        self.endpoint = hc_core_socket_path(home)
        work = home / "work"
        work.mkdir()
        program = home / "claude"
        program.write_text("#!/bin/sh\nexit 1\n")
        program.chmod(0o755)
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            listen = f"tcp/127.0.0.1:{reservation.getsockname()[1]}"
        self.app = app = DaemonApplication(
            state_dir=home / "state", socket_path=home / "state" / "daemon.sock", node_id="node-1",
            owner="owner", user_id=UNIT_USER_ID, mobe_home=home, zenoh_listen=(listen,), zenoh_connect=(),
            **daemon_dependencies(),
        )
        app.network_isolated = True
        write_log = app._log

        def log(level, component, event, **fields):
            self.events.append((event, fields))
            write_log(level, component, event, **fields)

        app._log = log
        app._member_terminal_supervisor = PrivateCoreSupervisor(
            home, lock=_lock(), acquirer=lambda: home / "hc", launcher=lambda *_: self.start_host(),
            active_launch_rows_source=lambda: _active_members(app),
        )
        self.agent = app.agents.create("writer")
        self.row = HarnessLaunchSpec(
            "claude", "writer", False, member=member, session_ref=self.session, cwd=str(work),
            command=(str(program),),
        )
        app.desired_state.upsert_harness(self.row)
        self.address = app._canonical_harness_uri("writer", self.row)

    def start_host(self) -> None:
        if self.host is None:
            self.host = _Host(self.endpoint, self.programs)

    def run_program_before_the_restart(self) -> None:
        launch = uuid4().hex
        directory = self.app.state_dir / f"claude-member-{launch}"
        write_private_file_atomic(directory / "session-ref", self.session.encode(), exclusive=True)
        write_private_file_atomic(directory / "member-report.sha256", bytes(32), exclusive=True)
        identity = self.agent.agent_id, self.member, "tui"
        labels = {**member_terminal_labels(*identity, "digest"), "mobe.launch_id": launch}
        self.first_launch = launch
        self.terminal = HcClient(self.endpoint).terminal_run(
            ["claude"], labels=labels, name=member_terminal_name(*identity)).address

    def restart_daemon(self) -> None:
        """Start the runtime over the stored rows and let the restore round end."""
        self.app._start_runtime()
        self.app._start_restore_thread(self.app._startup_step)
        self.app._restore_thread.join(RESTORE_SECONDS)
        assert not self.app._restore_thread.is_alive(), self.events[-20:]
        assert self.app._restore_error is None and self.app._restore_done.is_set()

    def published(self) -> bool:
        return self.address in self.app._routes.registered()

    def status(self) -> dict | None:
        return next((row for row in self.app._harnesses.status() if row["id"] == f"claude:{self.member}"), None)

    def running(self) -> bool:
        return bool((self.status() or {}).get("running"))

    def stored(self) -> str | None:
        return next((row.status for row in self.app.desired_state.load().harnesses
                     if (row.name, row.member) == ("writer", self.member)), None)

    def starts(self) -> list[list[str]]:
        frames = tuple(self.host.frames) if self.host is not None else ()
        runs = [frame["params"] for frame in frames if frame["method"] == "terminal.run"]
        return [run["argv"] for run in runs if run["labels"].get("mobe.member") == self.member
                and run["labels"].get("mobe.launch_id") != self.first_launch]

    def wait(self, condition) -> bool:
        deadline = time.monotonic() + LATER_SECONDS
        while not condition() and time.monotonic() < deadline:
            time.sleep(0.05)
        return condition()

    def measure(self, moment: str) -> dict:
        listed = [row for row in self.app.handle("agent.list", {})["agents"] if {"writer", self.agent.uri} & {row.get("actor"), row.get("name"), row.get("uri")}]
        seen = {
            "moment": moment, "published": self.published(), "running": self.running(), "stored": self.stored(),
            "starts": len(self.starts()), "status": self.status(), "agentList": listed,
            "log": [event for event in self.events
                    if event[0].startswith(("harness.", "member.", "cell.reconcile", "daemon.restore"))],
        }
        print("MEASURED", json.dumps(seen, default=str))
        return seen

    def close(self) -> None:
        with ExitStack() as stack:
            for program in self.programs:
                stack.callback(program.wait)
                stack.callback(program.kill)
            if self.host is not None:
                stack.callback(self.host.close)
            stack.callback(self.app._close_home_lease)
            stack.callback(self.app._close)


@pytest.fixture
def world(tmp_path_factory, request):
    built = _World(tmp_path_factory.mktemp("hc"), getattr(request, "param", "editor"))
    try:
        yield built
    finally:
        built.close()


def test_a_running_member_stays_reachable_while_the_host_is_silent(world) -> None:
    world.start_host()
    world.run_program_before_the_restart()
    world.host.silent = True
    world.restart_daemon()
    seen = world.measure("host silent")
    assert seen["starts"] == 0 and seen["stored"] == "running", seen
    assert seen["published"], seen


@pytest.mark.parametrize("silent_first", [False, True], ids=["answers-at-once", "silent-first"])
def test_a_program_that_still_runs_is_adopted_and_reachable(world, silent_first) -> None:
    world.start_host()
    world.run_program_before_the_restart()
    world.host.silent = silent_first
    world.restart_daemon()
    world.host.silent = False
    world.wait(world.running)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("host answers, program runs")
    assert seen["starts"] == 0, seen
    assert seen["running"], seen
    assert seen["published"], seen


@pytest.mark.parametrize("silent_first", [False, True], ids=["answers-at-once", "silent-first"])
def test_a_program_that_ended_is_not_shown_as_running(world, silent_first) -> None:
    world.start_host()
    world.run_program_before_the_restart()
    world.host.silent = silent_first
    world.host.finish_terminal(world.terminal)
    world.restart_daemon()
    world.host.silent = False
    world.wait(lambda: world.stored() != "running")
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("host answers, program ended")
    assert seen["starts"] == 0 and not seen["running"], seen
    assert seen["stored"] == "stopped", seen


@pytest.mark.parametrize("silent_first", [False, True], ids=["answers-at-once", "silent-first"])
def test_a_program_the_host_lost_is_started_again_with_its_session(world, silent_first) -> None:
    world.start_host()
    world.host.silent = silent_first
    world.restart_daemon()
    world.host.silent = False
    _assert_started_again(world, "host answers, no terminal")


@pytest.mark.parametrize("world", ["editor", "writer"], indirect=True, ids=["named-member", "agent-itself"])
def test_after_a_machine_restart_a_member_that_ran_is_started_again(world) -> None:
    world.restart_daemon()
    _assert_started_again(world, "no host after a machine restart")


def _assert_started_again(world: _World, moment: str) -> None:
    world.wait(world.running)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure(moment)
    assert seen["starts"] == 1, seen
    assert world.session in world.starts()[0], seen
    assert seen["running"] and seen["published"], seen
