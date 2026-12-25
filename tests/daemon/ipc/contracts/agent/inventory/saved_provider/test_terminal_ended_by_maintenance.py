"""PROBE, not for merging: what an Agent does after maintenance ended its terminal program.

It continues the case ``taken-back-first`` of ``test_terminal_after_restart.py``. The program is a real child in a
pseudo-terminal, a row from an earlier daemon names it, the Agent runs it, and the real ``collect_orphans`` ends it.
One part is joined by hand: the Agent gets this program from its first start here, not by a restore after a crash.

Real: the daemon application, ``agent.start``, the launcher and connector, the runtime with the production restart
delay, its maintenance and restart rounds, and the wake path. Stand-ins: the terminal host, and a message that is
said to wait in the inbox, after which the two calls that production makes for it run. Only claude is measured.
Claude writes its conversation into a file only after the first message. ``conversation`` is that file, written by the
case where Claude would write it; ``none-yet`` is a program that ended before that. The session id on the command line
is all that can be compared.

The ``ROW`` line is printed before anything is asserted. A green case records what happens today, not what should
happen. The file runs unchanged on 0.5.6.2.
"""

from __future__ import annotations

import json
import sys
import time
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest

from mobe.cli.output.status import render_agent_list
from mobe.core.runtime.harness.actor import actor as runtime_module
from mobe.core.runtime.ports import TerminalEvidence

from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor
from tests.daemon.processes.recovery.test_terminal_after_restart import Program

from .test_which_provider_runs import rig  # noqa: F401

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")
WATCHED_SECONDS = {"conversation": 5.0, "none-yet": 1.0}


class RealTerminals(Supervisor):
    """The stand-in host, but every terminal holds a real program and is seen to end when that program ends."""

    def __init__(self, first: Program) -> None:
        super().__init__()
        self.prepared, self.programs = [first], {}

    def ensure_running_and_run_terminal(self, argv, **options):  # type: ignore[no-untyped-def]
        if self.prepared:
            program = self.prepared.pop()
        else:
            program = Program(True)
            program.wait_until_ready()
        address = super().ensure_running_and_run_terminal(argv, **options)
        *before, row = self.rows
        self.programs[row.ref] = program
        self.rows = (*before, replace(row, process_pid=program.child.pid))
        return address

    def member_roles_snapshot(self, keys):  # type: ignore[no-untyped-def]
        self.rows = tuple(
            row if self.programs[row.ref].alive() else replace(row, evidence=TerminalEvidence.PROGRAM_ENDED)
            for row in self.rows)
        return super().member_roles_snapshot(keys)


@pytest.fixture
def old_program(app, monkeypatch):  # type: ignore[no-untyped-def]
    program = Program(True)
    try:
        program.wait_until_ready()
        path = app.state_dir / "orphan-processes.json"
        path.write_text(json.dumps({"schema": "mobe.orphan-processes/v1", "journal_seq": 0, "orphans": [{
            "orphan_id": f"claude:worker:{program.child.pid}:{program.marker}", "harness_id": "claude:worker",
            "pid": program.child.pid, "marker": program.marker, "observed": True,
            "first_seen_ms": int(time.time() * 1000), "owner_id": "old-daemon", "orphan_since_ms": None,
            "last_probe_ms": None, "gc_attempts": 0, "state": "alive", "detail": None, "unknown_since_ms": None,
            "last_probe_error": None, "probe_failures": 0, "next_probe_ms": None}]}))
        monkeypatch.setattr(runtime_module, "HarnessRuntimeActor", partial(
            runtime_module.HarnessRuntimeActor, orphan_state_path=path, restart_backoff_seconds=1.0))
        yield program
    finally:
        program.end()


def _session(command):  # type: ignore[no-untyped-def]
    option = "--resume" if "--resume" in command else "--session-id"
    return option, command[command.index(option) + 1]


@pytest.mark.parametrize("kept", ["conversation", "none-yet"])
def test_what_the_agent_does_after_maintenance_ended_its_program(old_program, rig, kept):  # type: ignore[no-untyped-def]  # noqa: F811
    app, terminals = rig.app, RealTerminals(old_program)
    rig.supervisor = terminals
    seen: dict[str, object] = {"case": kept}

    def saved():  # type: ignore[no-untyped-def]
        return [(row.status, row.session_ref) for row in app.desired_state.load().harnesses]

    def look(moment: str) -> None:
        row, _ = rig.shown()
        shown = render_agent_list({"agents": [row]}).splitlines()
        seen[moment] = {"launches": len(terminals.launches), "saved": saved(), "cli": shown,
                        "agent.list": {name: row.get(name) for name in (
                            "status", "state", "running", "online", "runState", "startupFailure", "warnings")}}

    def rounds() -> None:
        until = time.monotonic() + WATCHED_SECONDS[kept]
        while time.monotonic() < until:
            app._harnesses.reconcile()
            app._restore_wake_scan(int(time.time() * 1000))
            time.sleep(0.25)

    def by_hand(step: str) -> None:
        before = len(terminals.launches)
        try:
            answer = sorted(rig.start("interactive"))
        except Exception as error:
            answer = f"{type(error).__name__}: {error}"
        look(f"after: {step}")
        seen[step] = {"answer": answer, "launched": len(terminals.launches) - before}

    try:
        rig.create()
        rig.start("interactive")
        look("running")
        if kept == "conversation":
            (command, options), = terminals.launches
            session = _session(command)[1]
            file = Path(options["env"]["CLAUDE_CONFIG_DIR"], "projects", "made-up", f"{session}.jsonl")
            file.parent.mkdir(parents=True)
            file.write_text(json.dumps({"type": "user", "sessionId": session, "cwd": str(rig.folder)}) + "\n")
        app._harnesses.actor.collect_orphans()
        seen["ended by maintenance"] = not old_program.survives(5.0)
        look("just ended")
        rounds()
        look("after the restart rounds")
        spec, = app.desired_state.load().harnesses
        seen["the next daemon would start it"] = rig.connector.automatic_restore_allowed(spec)
        app._pending_restore_work = lambda _agent: True
        seen["wake for a message"] = app._wake_dormant_agent("worker", reason="pending-work")
        app._wake_pending_dormant_agents()
        rounds()
        look("after a message")
        by_hand("start by hand")
        if len(terminals.launches) == 1:
            app.handle("agent.stop", {"name": "worker"})
            by_hand("start by hand after agent.stop")
        seen["sessions"] = [_session(command) for command, _ in terminals.launches]
    finally:
        print("ROW " + json.dumps(seen, ensure_ascii=False, default=str))
        for program in terminals.programs.values():
            if program is not old_program:
                program.end()
    assert seen["ended by maintenance"]
    assert seen["after the restart rounds"]["launches"] == 1
    assert [status for status, _ in seen["after the restart rounds"]["saved"]] == ["stopped"]
    assert not seen["the next daemon would start it"]
    assert not seen["wake for a message"] and seen["after a message"]["launches"] == 1
    first, *later = seen["sessions"]
    if kept == "conversation":
        assert seen["start by hand"]["launched"] == 1 and later == [("--resume", first[1])]
    else:
        assert seen["start by hand"]["launched"] == 0
        assert "no claude session file" in seen["start by hand"]["answer"]
        assert seen["start by hand after agent.stop"]["launched"] == 1
