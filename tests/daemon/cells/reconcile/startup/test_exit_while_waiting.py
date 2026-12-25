"""Ending the program while a rule change waits for it, on an Agent started by ``agent start``.

The whole production path over the terminal host stand-in (``tests/support/members/terminals.py``). The program is
working, so the restart waits; then it ends by itself. One new terminal must follow, with the new model and the same
conversation. The order of the two observers of the end is fixed by the case: the restart's own check, or the
daemon's liveness pass, which stores the member as stopped.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any

import pytest

from mobe.core.domain.cells.ports import MemberTurnSet
from mobe.core.domain.cells.reconcile import ReconcileMemberPhase
from mobe.core.app.composition.cells import cell_runtime
from mobe.core.runtime.ports import TerminalEvidence
from tests.daemon.cells.actor.actor_support import wait_until
from tests.identity.agents.registry.entity.support import _close_test_applications as _close_test_applications
from tests.support.members.terminals import durable_rows, terminal_rig as terminal_rig


def _member(app: Any) -> Any:
    snapshot = app._cell_reconcile_coordinator.snapshot(app.agents.require("foo").cell_id)
    return None if snapshot is None or not snapshot.members else snapshot.members[0]


@pytest.mark.parametrize("first", ["restart-check", "liveness-pass"])
def test_ending_the_program_restarts_it_once_with_the_new_model(
    terminal_rig: Any, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    app, terminals = terminal_rig
    host = terminals.supervisor
    assert app.handle("agent.start", {"name": "foo", "harness": "claude", "cwd": app.test_workspace})["ok"]
    wait_until(lambda: (member := _member(app)) is not None and member.phase is ReconcileMemberPhase.READY
               and member.policy_digest, timeout=15.0)
    session = durable_rows(app)[0].session_ref
    launches = len(terminals.launches)
    live, = host.rows
    host.report(live.launch_id, "working")

    agent = app.agents.require("foo")
    runtime = cell_runtime(app)
    cell = runtime.lookup(agent.cell_id)
    members = dict(cell.param("cell.members") or {})
    members[agent.uri] = {**members.get(agent.uri, {}), "model": "opus"}
    params = {key: cell.param(key) for key in cell.params}
    runtime.update(cell.cell_id, params={**params, "cell.members": members}, expect_revision=cell.revision)
    wait_until(lambda: _member(app).waiting_for_restart_turn, timeout=15.0)
    assert len(terminals.launches) == launches

    ended = (replace(live, evidence=TerminalEvidence.PROGRAM_ENDED),)
    if first == "liveness-pass":
        with monkeypatch.context() as held:
            held.setattr(terminals.connector, "open_turns", lambda *_: MemberTurnSet())
            host.rows = ended
            app._harnesses.reconcile()
            print("MEASURED row after the liveness pass:", [row.status for row in durable_rows(app)])
    else:
        host.rows = ended

    wait_until(lambda: len(terminals.launches) == launches + 1
               and _member(app).phase is ReconcileMemberPhase.READY, timeout=15.0)
    time.sleep(1.5)
    assert len(terminals.launches) == launches + 1 and len(host.rows) == 1
    argv, _ = host.launches[-1]
    assert "opus" in argv and argv[argv.index("--resume") + 1] == session, argv
    row, = durable_rows(app)
    assert (row.status, row.session_ref, row.model) == ("running", session, "opus")
