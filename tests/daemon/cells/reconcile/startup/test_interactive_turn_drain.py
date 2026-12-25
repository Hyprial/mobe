"""A configuration-driven restart waits for the state hc reports.

While nothing was reported the wait has no end: the old program stays and no second one starts. A message that arrives
meanwhile types no line into it, because nothing is typed before the first report (``terminals/notices.py``).

A user who ends the program while the restart waits gets it: one new launch with the new rules and the same session,
whether the restart's own check or the daemon's liveness pass sees the end first.
"""
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate

import json
import time
from contextlib import nullcontext
from functools import partial
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.composition.cells.reconcile import CellReconcileStartBarrier
from mobe.core.app.hooks.service import DaemonHookService, TurnObserver
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.app.terminals.members import launch_resource_token
from mobe.core.domain.cells.ports import MemberTurnSet
from mobe.core.domain.cells.reconcile import ReconcileMemberPhase
from mobe.core.runtime.agent.home.environment import ChildEnvironmentLaunch, build_complete_child_environment
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.core.runtime.ports import TerminalEvidence
from mobe.kernel import HarnessLaunchSpec, HookBus
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.cells.reconcile.startup.test_startup_adopt import (
    _World,
    _no_template_seed as _no_template_seed,
)
from tests.daemon.harnesses.interactive.claude_connector.test_production import (
    Supervisor,
)
from tests.daemon.inbox.authority.full_writer.support import authority as authority
from tests.support.members.fake_programs import fake_programs as fake_programs
from tests.support.members.terminal_host import pi_launch_inputs

pytestmark = pytest.mark.usefixtures("fake_programs")

def _codex_inputs(home):
    """The roots, child environment and program of a codex member that exist only under ``home``."""

    roots = SimpleNamespace(native_root=home / "native", tool_home=home / "home", workspace_root=home / "work")
    for folder in vars(roots).values():
        folder.mkdir(mode=0o700)
    program = home / "codex"
    program.touch(mode=0o700)

    def complete(_spec, worker):
        folders = {"HOME": str(roots.tool_home), "CODEX_HOME": str(roots.native_root)}
        return ChildEnvironmentLaunch(environment=build_complete_child_environment(
            base={"PATH": "/usr/bin:/bin", **folders}, generated=worker.identity_environment(),
        ), actor=worker.actor)

    return SimpleNamespace(harness="codex", roots=roots), complete, str(program), str(roots.workspace_root)


@pytest.fixture
def member_launch(request, tmp_path_factory, authority, monkeypatch):
    home = tmp_path_factory.mktemp("d")
    harness = getattr(request, "param", "claude")
    row, context, complete = {"headless": False, "session_ref": str(uuid4())}, None, None
    if harness == "pi":
        pi, context = pi_launch_inputs(HarnessLaunchSpec("claude", "worker", False), tmp_path_factory.mktemp("pi"))
        row.update(harness="pi", cwd=pi.cwd, command=pi.command, args=pi.args, model_provider="anthropic")
    if harness == "codex":
        context, complete, program, workdir = _codex_inputs(tmp_path_factory.mktemp("codex").resolve())
        row.update(harness="codex", cwd=workdir, command=(program,))
    world = _World(home, barrier=CellReconcileStartBarrier(opened=False), row=row)
    app = world.app
    app.state_dir.chmod(0o700)
    app.mobe_home.mkdir(mode=0o700, exist_ok=True)
    app.mobe_home.chmod(0o700)
    app.epoch = "daemon-a"
    app.agents.require = app.agents.get
    app._harness_entry_member = lambda _agent: None
    app._agent_session_domains = SimpleNamespace(
        agent=SimpleNamespace(resolve_workspace_path=lambda _: home)
    )
    host = Supervisor()
    app._member_terminal_supervisor = host
    bus = HookBus(actor_host=world.actor_hosts.host_for("hooks"))
    hooks = DaemonHookService(
        bus=bus,
        config_path_for_agent=lambda _: home / "hooks.json",
        consumers={},
        handler_notifier=lambda *_args, **_kw: None,
        member_turn_inbox=authority[0],
    )
    connector = MemberTerminalConnector(
        app,
        inbox=authority[0],
        supervisor_for=lambda _: host,
        observe=TurnObserver(hooks).observe_carrier_turn,
        drain_member_turns=hooks.drain_member_turns,
    )
    app._member_terminal_connector = connector
    if harness == "codex":
        app._agent_runtime_launch_custody = lambda _context: nullcontext()
        monkeypatch.setattr("mobe.core.app.terminals.connector.codex.member_start_text", lambda *_: None)
    launcher = HarnessLauncher(
        child_environment_factory=complete,
        interactive_connectors={harness: connector},
        worker_channel_factory=lambda spec: build_worker_channel(
            actor=world.worker.uri,
            session_ref=spec.session_ref,
            mobe_home=app.mobe_home,
            state_dir=app.state_dir,
            runtime_context=context,
        ),
    python_delivery_gate=python_worker_delivery_gate)
    app.desired_state.upsert_harness(world.spec)
    world.launcher.start = launcher.start
    try:
        world.harnesses.start(world.spec)
        assert world.harnesses.wait_ready(harness, "worker", 5.0), world.logged
        world.declare_member(None if harness == "claude" else {"kind": harness})
        world.barrier.open()
        wait_until(
            lambda: (
                world.member_phase(ReconcileMemberPhase.READY)
                or world.member_phase(ReconcileMemberPhase.FAILED)
            )
        )
        assert world.member_phase(ReconcileMemberPhase.READY), world.member().last_error
        yield world, host, connector
    finally:
        connector.close()
        bus.close()
        world.close()


def _launch_token(world, connector, host):
    """The row's status and launch token, and for each process of the running terminal its token and whether
    it still counts as the current launch."""

    state = world.app.desired_state.load()
    row = world.persisted_row()
    live = {item.launch_id for item in host.rows}
    return (row.status, str(launch_resource_token(state, row))[:8], [
        (process.token[:8], process._launch_current())
        for process in tuple(connector._processes) if process.observed.launch_id in live])


def _drift(world, host):
    kind = {} if world.spec.harness == "claude" else {"kind": world.spec.harness}
    world.declare_member({**kind, "model": "opus"})
    revision = world.runtime.lookup(world.worker.cell_id).revision
    wait_until(lambda: world.coordinator.snapshot(world.worker.cell_id).effective_revision == revision)
    wait_until(lambda: bool(host.removed) or world.member().waiting_for_restart_turn)
    assert not host.removed, "configuration drift stopped the live launch before drain"
    assert world.member().waiting_for_restart_turn


def _restarted(world, host):
    wait_until(lambda: len(host.launches) == 2 and world.member_phase(ReconcileMemberPhase.READY))
    assert len(host.removed) == 1 and world.persisted_row().model == "opus"
    assert world.persisted_row().session_ref == world.spec.session_ref


@pytest.mark.parametrize("state", ["working", "blocked"])
def test_config_drift_waits_until_the_program_is_done(member_launch, state):
    world, host, connector = member_launch
    (process,) = connector._processes
    launch = process.observed.launch_id
    host.report(launch, state)
    assert not connector.open_turns(world.worker.agent_id, "worker").complete
    _drift(world, host)
    host.report(launch, "idle")
    _restarted(world, host)


def test_config_drift_waits_for_a_program_that_reported_nothing(member_launch):
    world, host, connector = member_launch
    _drift(world, host)
    (process,) = connector._processes
    host.report(process.observed.launch_id, "done")
    _restarted(world, host)


def test_no_report_keeps_the_old_program_alone_and_types_nothing(member_launch):
    world, host, connector = member_launch
    (process,) = connector._processes
    old = host.rows
    _drift(world, host)
    connector.notices.arrived(process.binding.actor)
    time.sleep(1.6)
    assert len(host.launches) == 1 and not host.removed and host.rows == old
    assert world.member().waiting_for_restart_turn and world.member().running
    assert host.sent == [] and process.running


def test_terminal_loss_releases_drift_but_missing_observation_does_not(member_launch):
    world, host, connector = member_launch
    host.report(host.rows[0].launch_id, "working")
    _drift(world, host)
    original = host.rows
    host.rows = None
    assert not connector.open_turns(world.worker.agent_id, "worker").complete
    host.rows = (replace(original[0], launch_id=uuid4().hex),)
    replacement = connector.open_turns(world.worker.agent_id, "worker")
    assert replacement.launch_id == host.rows[0].launch_id and not replacement.complete
    assert world.member().waiting_for_restart_turn and not host.removed
    host.rows = ()
    wait_until(lambda: len(host.launches) == 2 and world.member_phase(ReconcileMemberPhase.READY))
    assert world.persisted_row().model == "opus"
    assert world.persisted_row().session_ref == world.spec.session_ref


def _continues(argv, session_ref):
    """Claude and Codex name the session in a word of the command; Pi's loader takes it in the JSON of its last word."""

    payloads = [json.loads(word) for word in argv if word.startswith("{")]
    for payload in payloads:
        if "sessionId" in payload:
            print("MEASURED loader session:", payload["sessionId"], payload["requireExistingSession"])
            return (payload["sessionId"], payload["requireExistingSession"]) == (session_ref, True)
    return session_ref in argv


@pytest.mark.parametrize("member_launch", ["claude", "pi", "codex"], indirect=True)
@pytest.mark.parametrize("first", ["restart-check", "liveness-pass"])
def test_ending_the_program_lets_the_waiting_restart_run(member_launch, monkeypatch, first):
    world, host, connector = member_launch
    token = partial(_launch_token, world, connector, host)
    print("MEASURED before the restart:", token())
    host.report(host.rows[0].launch_id, "working")
    _drift(world, host)
    live, = host.rows
    if first == "liveness-pass":
        with monkeypatch.context() as held:
            held.setattr(connector, "open_turns", lambda *_: MemberTurnSet())
            host.rows = (replace(live, evidence=TerminalEvidence.PROGRAM_ENDED),)
            world.harnesses.reconcile()
            print("MEASURED row after the liveness pass:", world.persisted_row().status)
    else:
        host.rows = (replace(live, evidence=TerminalEvidence.PROGRAM_ENDED),)
    wait_until(lambda: len(host.launches) == 2 and world.member_phase(ReconcileMemberPhase.READY), timeout=15.0)
    time.sleep(1.5)
    print("MEASURED after the restart:", token())
    argv, _ = host.launches[1]
    row = world.persisted_row()
    assert len(host.launches) == 2 and len(host.rows) == 1
    assert any("opus" in word for word in argv), argv
    assert _continues(argv, world.spec.session_ref), argv
    assert (row.status, row.session_ref, row.model) == ("running", world.spec.session_ref, "opus")
