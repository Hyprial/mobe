"""A configuration-driven restart waits for the state hc reports."""
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate

from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.composition.cells.reconcile import (
    CellReconcileStartBarrier,
    nudge_member_reconcile,
)
from mobe.core.app.hooks.service import DaemonHookService, TurnObserver
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.domain.cells.reconcile import ReconcileMemberPhase
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.kernel import HookBus
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.cells.reconcile.startup.test_startup_adopt import (
    _World,
    _no_template_seed as _no_template_seed,
)
from tests.daemon.harnesses.interactive.claude_connector.test_production import (
    Supervisor,
)
from tests.daemon.inbox.authority.full_writer.support import authority as authority
from tests.support.members.model_binding import child_environment, select_model


@pytest.fixture
def member_launch(tmp_path_factory, authority, monkeypatch):
    home = tmp_path_factory.mktemp("d").resolve()
    world = _World(
        home,
        barrier=CellReconcileStartBarrier(opened=False),
        row={"headless": False, "session_ref": str(uuid4())},
    )
    app = world.app
    agent_home = app._agent_registry.home_receipt(world.worker.actor).path
    monkeypatch.setenv("HOME", str(agent_home))
    monkeypatch.setenv("USERPROFILE", str(agent_home))
    for variable in ("CLAUDE_CONFIG_DIR", "PI_CODING_AGENT_DIR", "CODEX_HOME"):
        monkeypatch.delenv(variable, raising=False)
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

    launcher = HarnessLauncher(
        child_environment_factory=lambda spec, worker: child_environment(app, spec, worker),
        interactive_connectors={"claude": connector},
        worker_channel_factory=lambda spec: build_worker_channel(
            actor=world.worker.uri,
            session_ref=spec.session_ref,
            mobe_home=app.mobe_home,
            state_dir=app.state_dir,
        ),
    python_delivery_gate=python_worker_delivery_gate)
    app.desired_state.upsert_harness(world.spec)
    world.launcher.start = launcher.start
    try:
        world.harnesses.start(world.spec)
        assert world.harnesses.wait_ready("claude", "worker", 5.0), world.logged
        world.declare_member()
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


def _drift(world, host):
    updated = replace(world.worker, harness_args={"claude": ("--verbose",)})
    world.worker = updated
    world.app.agents.items = [updated]
    cell = world.runtime.lookup(world.worker.cell_id)
    assert cell is not None
    world.runtime.update(
        cell.cell_id,
        name="worker-drifted",
        expect_revision=cell.revision,
    )
    world.runtime.run_once()
    revision = world.runtime.lookup(world.worker.cell_id).revision
    wait_until(lambda: world.coordinator.snapshot(world.worker.cell_id).effective_revision == revision)
    wait_until(lambda: bool(host.removed) or world.member().waiting_for_restart_turn)
    assert not host.removed, "configuration drift stopped the live launch before drain"
    assert world.member().waiting_for_restart_turn


def _restarted(world, host):
    wait_until(lambda: len(host.launches) == 2 and world.member_phase(ReconcileMemberPhase.READY))
    assert len(host.removed) == 1 and "--verbose" in host.launches[1][0]
    assert world.persisted_row().model == world.spec.model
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
    assert "--verbose" in host.launches[1][0]
    assert world.persisted_row().model == world.spec.model
    assert world.persisted_row().session_ref == world.spec.session_ref


def test_model_rebind_with_saved_session_drains_before_stopping(member_launch):
    world, host, connector = member_launch
    (process,) = connector._processes
    launch = process.observed.launch_id
    host.report(launch, "working")
    assert not connector.open_turns(world.worker.agent_id, "worker").complete
    select_model(world.app, {"name": world.worker.actor, "member": world.worker.uri}, "claude", "opus")
    world.runtime.run_once()
    nudge_member_reconcile(world.app, world.worker.actor)
    wait_until(lambda: bool(host.removed) or world.member().waiting_for_restart_turn)
    assert not host.removed, "model rebind stopped the live launch before drain"
    assert world.member().waiting_for_restart_turn
    host.report(launch, "idle")
    wait_until(lambda: len(host.removed) == 1 and world.member_phase(ReconcileMemberPhase.FAILED))
    assert len(host.launches) == 1
    assert "MODEL_RESUME_MISMATCH" in (world.member().last_error or "")
