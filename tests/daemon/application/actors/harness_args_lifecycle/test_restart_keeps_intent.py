"""An own-member restart keeps the agent's launch intent (I6-5 critic V3 P1-1).

Through the production lifecycle coordinator: a reconcile restart stops the
harness without removing its desired-state row, so a start that fails in the
window, or a daemon killed there, leaves a ``running`` row that boot restore
relaunches.

The three restart cases run the member as ``agent start`` makes it, in a terminal: the production launcher and member
terminal connector over the terminal stand-in (``_Terminals``), so boot restore asks the terminal host before it
starts. A start that fails and a daemon killed in the window are both placed at the call that opens the terminal, and a
launch is counted when the stand-in opens one. The stand-in outlives a daemon, as the terminal host does. The
stand-in also writes the conversation
file a real program writes, because a restart is refused when the file to resume is missing, and reports the program
idle, because a restart waits while nobody knows whether the program is at work. The
``launch_digests`` stand-in of this module is for ``real_rig``; ``terminal_rig`` puts the real reading back.
"""

from __future__ import annotations
from mobe.core.app.actor_custody import standalone_actor_host_registry

from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
import shutil
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from mobe.core.app.composition.cells import close_cell_runtime
from mobe.core.app.composition.cells.reconcile import member_full_access, member_launch_policy
from mobe.core.app.composition.events import CorrelatedDomainEvents
from mobe.core.app.composition.harness_ports import HarnessPortClient
from mobe.core.app.terminals import members
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.engine.transfer.archive.session_files import claude_project_dir_name
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.actor import HarnessRuntimeActor
from mobe.core.runtime.harness.worker_channel import WorkerAuthorityPolicy, build_worker_channel
from mobe.kernel import StateDatabase
from tests.support.members.launch_digests import launch_digests as launch_digests
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    _cell,
    _Launcher,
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
from tests.daemon.application.composition.composition.test_final_composition_lifecycle import (
    _Inbox,
    _LocalDelivery,
    _Transport,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor
from tests.identity.agents.registry.entity.support import (
    _TEST_APPLICATIONS,
    _close_test_applications as _close_test_applications,
    application,
)

_EXTRA_DENY = "Bash(mobe agent stop:*)"
_LIVE_DIGEST = members.live_terminal_digest


class _Terminals:
    def __init__(self, app: Any, supervisor: Any = None) -> None:
        self.app = app
        self.supervisor = app.test_supervisor = supervisor or Supervisor()
        self.launches: list[tuple[Any, Any, Any]] = []
        self.connector = MemberTerminalConnector(
            app, inbox=SimpleNamespace(has_pending_work=lambda _: False), drain_member_turns=lambda: None,
            supervisor_for=lambda _: self.supervisor)
        app._member_terminal_connector = self.connector
        self.automatic_restore_allowed = self.connector.automatic_restore_allowed
        self._launcher = HarnessLauncher(
            interactive_connectors={"claude": self.connector}, worker_channel_factory=self._channel,
            python_delivery_gate=python_worker_delivery_gate)

    def _channel(self, spec: Any) -> Any:
        launch = member_launch_policy(self.app, spec)
        return build_worker_channel(
            actor=self.app._canonical_harness_uri(spec.name, spec), session_ref=spec.session_ref or str(uuid4()),
            node_id=self.app.node_id, owner=self.app.owner, full_access=member_full_access(self.app, spec),
            mobe_home=self.app.mobe_home, state_dir=self.app.state_dir,
            authority=None if launch is None else WorkerAuthorityPolicy(
                dict(launch.launch_options), launch.version, launch.digest))

    def start(self, spec: Any) -> Any:
        opened = len(self.supervisor.launches)
        process = self._launcher.start(spec)
        if len(self.supervisor.launches) > opened:
            launch = member_launch_policy(self.app, spec)
            self.launches.append((spec, None if launch is None else dict(launch.launch_options), process))
            self._save_conversation(spec, process.session_ref)
            self.supervisor.report(self.supervisor.rows[-1].launch_id, "idle")
        return process

    def _save_conversation(self, spec: Any, session_ref: str) -> None:
        directory = Path(self.app.mobe_home) / "agents" / spec.name / "state"
        for part in ("sessions", "claude", claude_project_dir_name(spec.cwd)):
            directory = directory / part
            directory.mkdir(mode=0o700, exist_ok=True)
            directory.chmod(0o700)
        (directory / f"{session_ref}.jsonl").write_text("{}\n", encoding="utf-8")


@pytest.fixture
def terminal_rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(members, "live_terminal_digest", _LIVE_DIGEST)
    monkeypatch.setattr(members, "member_supervisor", lambda app: app.test_supervisor)
    app, terminals, close = _boot(tmp_path, monkeypatch, _Terminals)
    workspace = tmp_path / "work"
    workspace.mkdir()
    app.test_workspace = str(workspace)
    yield app, terminals
    close()


def _durable_rows(app: Any) -> list[Any]:
    state_db = StateDatabase(Path(app.state_dir) / "lifecycle-operations.sqlite3")
    store = DesiredStateStore(Path(app.state_dir) / "desired-state.json", state_db=state_db)
    return [spec for spec in store.load().harnesses if spec.name == "foo"]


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


def _break(launcher: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    start = launcher.start
    broken = {"on": True}

    def failing(spec: Any) -> Any:
        if broken["on"]:
            raise RuntimeError("spawn failed")
        return start(spec)

    monkeypatch.setattr(launcher, "start", failing)
    return broken


def _restored(app: Any, launcher: Any) -> None:
    launches = len(launcher.launches)
    app._restore_harnesses()
    wait_until(lambda: len(_rows(app, "foo")) == 1 and _rows(app, "foo")[0].running,
               timeout=15.0)
    assert len(launcher.launches) == launches + 1


def _no_terminal(terminals: _Terminals, monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    opens = terminals.supervisor.ensure_running_and_run_terminal
    broken = {"on": True}

    def failing(argv: Any, **kwargs: Any) -> Any:
        if broken["on"]:
            raise RuntimeError("spawn failed")
        return opens(argv, **kwargs)

    monkeypatch.setattr(terminals.supervisor, "ensure_running_and_run_terminal", failing)
    return broken


def _keeps_intent_after_failed_restart(app: Any, terminals: _Terminals, broken: dict[str, bool],
                                       cell_id: str) -> None:
    wait_until(lambda: (member := _member(app, cell_id)) is not None
               and member.last_error is not None, timeout=30.0)
    assert not any(row.running for row in _rows(app, "foo"))
    rows = _durable_rows(app)
    assert len(rows) == 1 and rows[0].status == "running", rows
    assert terminals.supervisor.rows == () and len(terminals.supervisor.launches) == 1
    broken["on"] = False
    _restored(app, terminals)
    assert len(terminals.supervisor.launches) == 2 and len(terminals.supervisor.rows) == 1


def test_a_policy_restart_whose_starts_fail_keeps_a_restorable_launch_intent(
    terminal_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, terminals = terminal_rig
    cell = _started_with_template(app)
    allow, deny = _template_rules()
    broken = _no_terminal(terminals, monkeypatch)
    _set_rules(app, "foo", allow=allow, deny=[*deny, _EXTRA_DENY])
    _keeps_intent_after_failed_restart(app, terminals, broken, cell.cell_id)


def test_a_first_compose_ensure_whose_starts_fail_keeps_a_restorable_launch_intent(
    terminal_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, terminals = terminal_rig
    _start_without_cell_policy(app, monkeypatch)
    broken = _no_terminal(terminals, monkeypatch)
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
        seen["rows"] = _durable_rows(app)
        entered.set()
        release.wait(30.0)
        raise RuntimeError("daemon killed")

    stop = terminals.supervisor.stop_member_terminal

    def observed_stop(row: Any, **kwargs: Any) -> None:
        seen["at_stop"] = _durable_rows(app)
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
    booted, relaunched, close = _boot(home, monkeypatch, _Terminals)
    try:
        _manager_healthy(booted)
        assert [row.status for row in _durable_rows(booted)] == ["running"]
        _restored(booted, relaunched)
        assert relaunched.launches[-1][0].name == "foo"
        assert len(relaunched.supervisor.launches) == 1 and len(relaunched.supervisor.rows) == 1
        _manager_healthy(booted)
    finally:
        close()


def _boot(home: Path, monkeypatch: pytest.MonkeyPatch, stand_in: Any = _Launcher) -> tuple[Any, Any, Any]:
    monkeypatch.setattr(shutil, "which", lambda name, *, path=None: f"/usr/bin/{name}")
    app = application(home)
    app._expire_previous_generation_lifecycle_state()
    launcher = stand_in(app)
    events = CorrelatedDomainEvents()
    actor = HarnessRuntimeActor(launcher, event_sink=events, desired_state=app.desired_state, actor_host_fallback=standalone_actor_host_registry, desired_state_io_factory=DesiredStateIoPort, orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process, automatic_restore_allowed=getattr(launcher, "automatic_restore_allowed", None))
    client = HarnessPortClient(actor, events)
    app._harnesses = client  # type: ignore[assignment]
    app._lifecycle_manager = None  # type: ignore[assignment]
    app._start_lifecycle_manager(
        transport=_Transport(), inbox=_Inbox(), local_delivery=_LocalDelivery(), harnesses=client,
    )
    app._restore_done.set()

    def close() -> None:
        if isinstance(launcher, _Terminals):
            launcher.connector.close()
        if app in _TEST_APPLICATIONS:
            close_cell_runtime(app)
            _TEST_APPLICATIONS.remove(app)
            app._close()
            app._close_home_lease()
        events.close()

    return app, launcher, close


def test_an_operator_stop_still_drops_the_intent_and_a_later_edit_does_not_resurrect_it(
    real_rig: Any,
) -> None:
    app, launcher = real_rig
    cell = _started_with_template(app)
    allow, deny = _template_rules()
    assert app.handle("agent.stop", {"name": "foo"})["ok"] is True
    assert _durable_rows(app) == []
    launches = len(launcher.launches)
    _set_rules(app, "foo", allow=allow, deny=[*deny, _EXTRA_DENY])
    wait_until(lambda: (member := _member(app, cell.cell_id)) is not None
               and "missing-local-facts" in (member.last_error or ""), timeout=30.0)
    assert len(launcher.launches) == launches
    assert _durable_rows(app) == []
    _manager_healthy(app)
