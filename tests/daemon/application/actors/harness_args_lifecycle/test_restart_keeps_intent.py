"""An own-member restart keeps the agent's launch intent (I6-5 critic V3 P1-1).

Through the production lifecycle coordinator: a reconcile restart stops the
harness without removing its desired-state row, so a start that fails in the
window, or a daemon killed there, leaves a ``running`` row that boot restore
relaunches.

The restart cases run the member as ``agent start`` makes it, in a terminal (``tests/support/members/terminals.py``),
so boot restore asks the terminal host before it starts. A start that fails and a daemon killed in the window are both
placed at the call that opens the terminal. The ``launch_digests`` stand-in of this module is for ``real_rig``.
"""

from __future__ import annotations

import shutil
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from mobe.kernel import StateDatabase
from tests.support.members.launch_digests import launch_digests as launch_digests
from tests.support.members.terminals import (
    Terminals,
    boot,
    durable_rows,
    no_terminal,
    restored,
    terminal_rig as terminal_rig,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    _cell,
    _member,
    _rows,
    _set_rules,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    _manager_healthy,
    _started_with_template,
    _start_without_cell_policy,
    _template_rules,
    real_rig as real_rig,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)
from tests.support.members.fake_programs import fake_programs as fake_programs

pytestmark = pytest.mark.usefixtures("fake_programs")

_EXTRA_DENY = "Bash(mobe agent stop:*)"


def _copy_restart_state(state_db: StateDatabase, home: Path) -> None:
    database = state_db.path
    database_files = {database.name, f"{database.name}-wal", f"{database.name}-shm"}
    ignore_ephemeral = shutil.ignore_patterns("*.sock", "*.lock", "*.lease")

    def ignore(directory: str, names: list[str]) -> set[str]:
        ignored = ignore_ephemeral(directory, names)
        if Path(directory) == database.parent:
            ignored.update(database_files.intersection(names))
        return ignored

    shutil.copytree(database.parent, home, dirs_exist_ok=True, ignore=ignore)
    with state_db.read() as reader, closing(sqlite3.connect(home / database.name)) as writer:
        reader.backup(writer)


def _keeps_intent_after_failed_restart(app: Any, terminals: Terminals, broken: dict[str, bool],
                                       cell_id: str) -> None:
    wait_until(lambda: (member := _member(app, cell_id)) is not None
               and member.last_error is not None, timeout=30.0)
    assert not any(row.running for row in _rows(app, "foo"))
    rows = durable_rows(app)
    assert len(rows) == 1 and rows[0].status == "running", rows
    assert terminals.supervisor.rows == () and len(terminals.supervisor.launches) == 1
    broken["on"] = False
    restored(app, terminals)
    assert len(terminals.supervisor.launches) == 2 and len(terminals.supervisor.rows) == 1


def test_a_policy_restart_whose_starts_fail_keeps_a_restorable_launch_intent(
    terminal_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, terminals = terminal_rig
    cell = _started_with_template(app)
    allow, deny = _template_rules()
    broken = no_terminal(terminals, monkeypatch)
    _set_rules(app, "foo", allow=allow, deny=[*deny, _EXTRA_DENY])
    _keeps_intent_after_failed_restart(app, terminals, broken, cell.cell_id)


def test_a_first_compose_ensure_whose_starts_fail_keeps_a_restorable_launch_intent(
    terminal_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, terminals = terminal_rig
    _start_without_cell_policy(app, monkeypatch)
    broken = no_terminal(terminals, monkeypatch)
    cell = _cell(app, "foo")[2]
    _keeps_intent_after_failed_restart(app, terminals, broken, cell.cell_id)


def test_a_daemon_killed_between_the_stop_and_the_start_restores_the_agent(
    terminal_rig: Any, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    app, terminals = terminal_rig
    _started_with_template(app)
    allow, deny = _template_rules()
    entered = threading.Event()
    release = threading.Event()
    seen: dict[str, list[Any]] = {}

    def blocked(_argv: Any, **_kwargs: Any) -> Any:
        seen["rows"] = durable_rows(app)
        entered.set()
        release.wait(30.0)
        raise RuntimeError("daemon killed")

    stop = terminals.supervisor.stop_member_terminal

    def observed_stop(row: Any, **kwargs: Any) -> None:
        seen["at_stop"] = durable_rows(app)
        stop(row, **kwargs)

    monkeypatch.setattr(terminals.supervisor, "stop_member_terminal", observed_stop)
    monkeypatch.setattr(terminals.supervisor, "ensure_running_and_run_terminal", blocked)
    _set_rules(app, "foo", allow=allow, deny=[*deny, _EXTRA_DENY])
    assert entered.wait(30.0)
    try:
        assert [row.status for row in seen["at_stop"]] == ["running"]
        assert [row.status for row in seen["rows"]] == ["running"]
        assert terminals.supervisor.rows == ()
        home = tmp_path_factory.mktemp("killed-home")
        _copy_restart_state(app.state_db, home)
    finally:
        release.set()
    booted, relaunched, close = boot(home, monkeypatch)
    try:
        _manager_healthy(booted)
        assert [row.status for row in durable_rows(booted)] == ["running"]
        restored(booted, relaunched)
        assert relaunched.launches[-1][0].name == "foo"
        assert len(relaunched.supervisor.launches) == 1 and len(relaunched.supervisor.rows) == 1
        _manager_healthy(booted)
    finally:
        close()


def test_an_operator_stop_still_drops_the_intent_and_a_later_edit_does_not_resurrect_it(
    real_rig: Any,
) -> None:
    app, launcher = real_rig
    cell = _started_with_template(app)
    allow, deny = _template_rules()
    assert app.handle("agent.stop", {"name": "foo"})["ok"] is True
    assert durable_rows(app) == []
    launches = len(launcher.launches)
    _set_rules(app, "foo", allow=allow, deny=[*deny, _EXTRA_DENY])
    wait_until(lambda: (member := _member(app, cell.cell_id)) is not None
               and "missing-local-facts" in (member.last_error or ""), timeout=30.0)
    assert len(launcher.launches) == launches
    assert durable_rows(app) == []
    _manager_healthy(app)
