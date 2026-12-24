# Decision record (file header; no inline comments by repository rule):
# - ``World`` models the parts of the machine a terminal teleport reads: the
#   programs with their process groups, and the hc core with its rows.  The
#   functions ``source_proof`` imported from the kernel are replaced with
#   ``raising=True``, so a renamed import fails here instead of leaving the
#   real process table in use.
# - The deactivation really stops, in the order production has: the launch row
#   is deleted, the connector's process kills and removes its terminal without
#   waiting for the program, and the core stops itself when no terminal is
#   left, after which every look answers ``None``.
# - The connector, the desired-state store and the start fence are the real
#   ones.  Only the process objects and the lifecycle runner are stand-ins; the
#   runner asks the fence first, as the real one does.
"""A machine model for the source side of a terminal agent's teleport."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import mobe.core.engine.teleport as teleport_pkg
from mobe.core.app.lifecycle_manager import LifecycleKind
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.app.terminals.members import put_back_stopped_launch
from mobe.core.app.terminals.move_fence import move_fence
from mobe.core.engine.teleport.wiring import source_proof
from mobe.core.runtime.agent.desired_state.store import DesiredStateStore
from mobe.core.runtime.ports.interface import (
    MemberTerminalKey,
    ObservedTerminal,
    TerminalEvidence,
)
from mobe.kernel import (
    HarnessLaunchSpec,
    ProcessLiveness,
    ProcessLivenessProbeError,
    ProcessLivenessState,
)

AGENT_ID = "a." + "b" * 26
URI = "agent://owner-1/node-a/w1"


@dataclass
class Program:
    birth: str
    dies_when_killed: bool = True
    probes_left: int = 0
    killed: bool = False
    gone: bool = False
    children: int = 0
    leads_group: bool = True
    birth_readable: bool = True
    other_user: bool = False


@dataclass
class World:
    member: str = "w1"
    programs: dict[int, Program] = field(default_factory=dict)
    rows: list[ObservedTerminal] = field(default_factory=list)
    other_terminals: int = 0
    core: str | None = "core-1"
    group_table_readable: bool = True
    probe_error: OSError | None = None
    removed: list[str] = field(default_factory=list)

    def run(self, role: str, ref: str, pid: int, **program: Any) -> ObservedTerminal:
        self.programs[pid] = Program(birth=f"birth-{pid}", **program)
        return self.row(role, ref, pid, TerminalEvidence.LIVE)

    def row(
        self, role: str, ref: str, pid: int | None, evidence: TerminalEvidence
    ) -> ObservedTerminal:
        row = ObservedTerminal(
            key=MemberTerminalKey(AGENT_ID, self.member, role),
            ref=ref,
            evidence=evidence,
            spec_digest="digest-1",
            core_id=self.core,
            launch_id=ref.encode().hex().ljust(32, "0"),
            process_pid=pid,
        )
        self.rows.append(row)
        return row

    def end(self, pid: int) -> None:
        self.programs[pid].gone = True
        self.programs[pid].children = 0

    def restart_core_empty(self) -> None:
        self.core, self.rows = "core-2", []

    def member_roles_snapshot(self, keys: Any) -> tuple[ObservedTerminal, ...] | None:
        if self.core is None:
            return None
        return tuple(row for key in keys for row in self.rows if row.key == key)

    def stop_member_terminal(
        self, observed: ObservedTerminal, *, ended_only: bool = False
    ) -> None:
        if self.core is None or observed.core_id != self.core:
            raise RuntimeError("Cannot stop a terminal after the core identity changed")
        if observed.evidence is TerminalEvidence.LIVE and not ended_only:
            self.programs[observed.process_pid].killed = True
        self.rows = [row for row in self.rows if row.ref != observed.ref]
        self.removed.append(observed.ref)
        if not self.rows and not self.other_terminals:
            self.core = None

    def birth(self, pid: int) -> str | None:
        program = self.programs.get(pid)
        if program is None or program.gone or not program.birth_readable:
            return None
        return program.birth

    def probe(self, pid: int) -> None:
        program = self.programs.get(pid)
        if program is None or program.gone:
            raise ProcessLookupError(pid)
        if program.killed and program.dies_when_killed:
            if program.probes_left == 0:
                program.gone = True
                raise ProcessLookupError(pid)
            program.probes_left -= 1
        if program.other_user:
            raise PermissionError(pid)
        if self.probe_error is not None:
            raise self.probe_error

    def probe_group(self, pid: int) -> ProcessLiveness:
        program = self.programs.get(pid)
        if program is None or (program.gone and not program.children):
            return ProcessLiveness(ProcessLivenessState.DEAD, observed=True, pid=pid)
        if not self.group_table_readable:
            raise ProcessLivenessProbeError("group is not readable")
        return ProcessLiveness(ProcessLivenessState.ALIVE, observed=True, pid=pid)

    def group_has_live_members(self, pid: int) -> bool | None:
        if not self.group_table_readable:
            return None
        return bool(self.programs[pid].children) or not self.programs[pid].gone


def install(monkeypatch: pytest.MonkeyPatch, world: World) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    monkeypatch.setattr(source_proof, "TERMINAL_QUIESCE_SECONDS", 0.05)
    monkeypatch.setattr(source_proof, "TERMINAL_QUIESCE_POLL_SECONDS", 0.001)
    for name, value in {
        "process_birth_identity": world.birth,
        "probe_process": world.probe,
        "probe_process_group_or_pid": world.probe_group,
        "linux_group_has_live_members": world.group_has_live_members,
        "darwin_group_has_live_members": world.group_has_live_members,
        "leads_own_process_group": lambda pid: world.programs[pid].leads_group,
        "process_exited_unreaped": lambda _pid, _birth: False,
    }.items():
        monkeypatch.setattr(source_proof, name, value)


class HeldProcess:
    """The part of ``MemberProcess`` a stop uses: kill, remove, forget."""

    def __init__(
        self, app: Any, world: World, spec: HarnessLaunchSpec, rows: tuple[Any, ...]
    ) -> None:
        self._app, self._world, self.spec, self._rows = app, world, spec, rows

    def identities(self) -> tuple[tuple[int, str], ...]:
        return tuple(
            (row.process_pid, f"birth-{row.process_pid}") for row in self._rows
        )

    def bind_if_confirmed(self) -> None:
        pass

    def stop(self) -> None:
        if self._world.core is None:
            raise RuntimeError("Cannot verify member terminal before stop")
        for row in self._rows:
            if row in self._world.rows:
                self._world.stop_member_terminal(row)
        self._app._member_terminal_connector.forget(self)


def held_by_connector(app: Any, world: World, *rows: ObservedTerminal) -> HeldProcess:
    (spec,) = app.desired_state.load().harnesses
    process = HeldProcess(app, world, spec, rows)
    return app._member_terminal_connector._register(process)


def make_app(tmp_path: Path, world: World, spec: HarnessLaunchSpec) -> Any:
    home = tmp_path / "home" / "agents" / "w1"
    (home / "workspace").mkdir(parents=True)
    home.chmod(0o700)
    (tmp_path / "state").mkdir()
    store = DesiredStateStore(tmp_path / "state" / "desired.json")
    store.upsert_harness(spec)
    record = SimpleNamespace(actor="w1", agent_id=AGENT_ID, uri=URI, entity_token="tok-1")
    marker_cleared: list[str] = []

    def clear_marker(actor: str, *, expected_entity_token: str) -> bool:
        assert expected_entity_token == record.entity_token
        marker_cleared.append(actor)
        return True

    app = SimpleNamespace(
        record=record,
        marker_cleared=marker_cleared,
        removed=[],
        remove_error=None,
        node_id="node-a",
        owner="owner-1",
        mobe_home=tmp_path / "home",
        state_dir=tmp_path / "state",
        agents=SimpleNamespace(
            get=lambda name: app.record if name == "w1" else None,
            require=lambda _name: app.record,
            clear_restore_disposition=clear_marker,
        ),
        _agent_registry=SimpleNamespace(
            home_receipt=lambda _actor: SimpleNamespace(path=str(home))
        ),
        desired_state=store,
        _harnesses=SimpleNamespace(reconcile_session_refs=lambda: {}),
        _routine_service=None,
        _member_terminal_supervisor=world,
        _lifecycle_spec=lambda launch: SimpleNamespace(
            agent_name=launch.name, launch=launch
        ),
        _require_resumable_session=lambda _spec, _ref: None,
        before_stop=lambda: None,
        create_error=None,
        kinds=[],
    )
    app._member_terminal_connector = MemberTerminalConnector(
        app, inbox=None, drain_member_turns=lambda: None, supervisor_for=lambda _app: world
    )
    app._teleport_put_back = lambda launch: put_back_stopped_launch(app, launch)
    app._teleport_fence = lambda: move_fence(app)

    def run_lifecycle(operation: Any, **_kwargs: Any) -> None:
        move_fence(app).refuse_operation(app, operation)
        launch = operation.target.launch
        app.kinds.append(operation.kind)
        if operation.kind is LifecycleKind.DEACTIVATE:
            app.before_stop()
            store.remove_harness(launch.harness, launch.name, launch.member)
            for process in tuple(app._member_terminal_connector._processes):
                process.stop()
        elif operation.kind is LifecycleKind.CREATE:
            if app.create_error is not None:
                raise app.create_error
            store.upsert_harness(launch)
        elif operation.kind is LifecycleKind.REMOVE:
            app.removed.append(launch)
            if app.remove_error is not None:
                raise app.remove_error
            app.record = None
            shutil.rmtree(home)

    app._run_lifecycle_operation = run_lifecycle
    return app


def running_member(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    harness: str = "claude",
    member: str | None = None,
    held: bool = True,
    configure: Callable[[World], None] = lambda _world: None,
    **program: Any,
) -> tuple[Any, World]:
    """A member with a live terminal ``t1``, program 101, and its launch row."""

    world = World(member=member or "w1")
    install(monkeypatch, world)
    app = make_app(
        tmp_path,
        world,
        HarnessLaunchSpec(harness, "w1", False, session_ref="sess-1", member=member),
    )
    row = world.run("tui", "t1", 101, **program)
    configure(world)
    if held:
        held_by_connector(app, world, row)
    return app, world
