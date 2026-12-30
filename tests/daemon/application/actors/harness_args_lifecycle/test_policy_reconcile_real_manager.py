"""Own-member restarts through the production lifecycle manager (I6-5 critic V2).

The rig of ``test_policy_reconcile`` with one difference: the lifecycle
manager is the one ``_start_lifecycle_manager`` composes (the production
``LifecycleCoordinator`` over the real journal), not the inline stand-in, so
its recovery scan runs over the journal rows member reconcile writes while
an own-member restart is in flight.

It also pins the integration critic P2-2 ruling: under a persistent
difference between the live and the desired digest, the drift restart runs
once per desired digest, never once per unrelated revision.
"""

from __future__ import annotations
from mobe.core.app.actor_custody import standalone_actor_host_registry

from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from mobe.core.domain.cells.reconcile import (
    CellReconcileState,
    MemberEffectAction,
    ReconcileMemberPhase,
)
from mobe.core.app.composition.cells import agents as cell_agents
from mobe.core.app.composition.cells import cell_runtime, close_cell_runtime
from mobe.core.app.composition.cells.reconcile import nudge_member_reconcile
from mobe.core.app.composition.events import CorrelatedDomainEvents
from mobe.core.app.composition.harness_ports import HarnessPortClient
from mobe.core.runtime.harness.actor import HarnessRuntimeActor
from mobe.core.runtime.harness.turn_delivery.channel.templates import (
    load_worker_channel_template,
)
from mobe.core.domain.pac.actors.coordinator import LaunchSpec
from mobe.core.domain.pac.actors.daemon import DaemonActorRuntime
from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    REFUSE_RULE,
    _cell,
    _digest,
    _Launcher,
    _member,
    _rows,
    _set_rules,
    _start,
)
from tests.daemon.application.composition.composition.test_final_composition_lifecycle import (
    _Inbox,
    _LocalDelivery,
    _Transport,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.support.members.launch_digests import launch_digests as launch_digests
from tests.support.members.model_binding import MODEL, Provider, save_agent_model, select_model
from tests.identity.agents.registry.entity.support import (
    _TEST_APPLICATIONS,
    _close_test_applications as _close_test_applications,
    application,
)
from tests.support.runtime._tmp import short_tmp_path as short_tmp_path

_EXTRA_DENY = "Bash(mobe agent stop:*)"


@pytest.fixture
def real_rig(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Any, _Launcher]]:
    tmp_path = tmp_path_factory.mktemp("hc")
    monkeypatch.setattr(shutil, "which", lambda name, *, path=None: f"/usr/bin/{name}")
    app = application(tmp_path)
    app.model_provider = Provider()
    launcher = _Launcher(app)
    events = CorrelatedDomainEvents()
    actor = HarnessRuntimeActor(launcher, event_sink=events, desired_state=app.desired_state, actor_host_fallback=standalone_actor_host_registry, desired_state_io_factory=DesiredStateIoPort, orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process)
    client = HarnessPortClient(actor, events)
    app._harnesses = client  # type: ignore[assignment]
    app._lifecycle_manager = None  # type: ignore[assignment]
    app._start_lifecycle_manager(
        transport=_Transport(), inbox=_Inbox(), local_delivery=_LocalDelivery(), harnesses=client,
    )
    app._restore_done.set()
    workspace = tmp_path / "work"
    workspace.mkdir()
    app.test_workspace = str(workspace)  # type: ignore[attr-defined]
    yield app, launcher
    if app in _TEST_APPLICATIONS:
        _shut_down(app)
    events.close()


def _shut_down(app: Any) -> Path:
    home = Path(app.state_dir)
    close_cell_runtime(app)
    _TEST_APPLICATIONS.remove(app)
    app._close()
    app._close_home_lease()
    return home


@pytest.mark.parametrize("entry", ["funnel", "pac"])
def test_invalid_home_refuses_start_before_the_harness_launches(real_rig: Any, entry: str) -> None:
    app, launcher = real_rig
    agent = app.agents.create("foo")
    save_agent_model(app, "foo", "claude")
    receipt = app._agent_registry.home_receipt(agent.actor)
    mirror = Path(receipt.path) / "state" / "home-receipt.json"
    saved = mirror.rename(mirror.with_suffix(".saved"))

    def launch() -> None:
        if entry == "pac":
            DaemonActorRuntime(app).start(
                "foo", LaunchSpec("claude", None, MODEL, app.test_workspace, ()),
                operation_id="test-start", identity_marker="pac:graph:worker:1:effect",
            )
        else:
            params = {"provider": "claude", "name": "foo", "cwd": app.test_workspace, "headless": False}
            assert app._ipc_lifecycle_start("lifecycle.start", params)["ok"]  # noqa: SLF001

    with pytest.raises(DaemonRequestError, match="invalid-receipt") as failure:
        launch()
    assert failure.value.code == "AGENT_ERROR"
    assert launcher.launches == []
    assert app.desired_state.load().harnesses == ()
    assert app.agents.require("foo").entity_token == agent.entity_token
    saved.rename(mirror)
    launch()
    assert len(launcher.launches) == 1


@pytest.mark.parametrize("legacy", [False, True], ids=["p2", "legacy"])
def test_readiness_managed_start_repairs_same_identity_before_teleport(
    real_rig: Any, tmp_path: Path, legacy: bool
) -> None:
    import shlex
    from mobe.core.engine.teleport.source.preflight import check_agent
    from mobe.core.engine.teleport.wiring.source import AppSourceHost

    app, launcher = real_rig
    if legacy:
        app.agents.create("foo", preferred_harness="claude")
    else:
        app.handle("agent.create", {"name": "foo", "preferredHarness": "claude"})
    agent = app.agents.require("foo")
    save_agent_model(app, "foo", "claude")
    registry = app._agent_registry
    home = Path(registry.home_receipt(agent.actor).path)
    with registry._db:
        registry._db.execute("DELETE FROM lifecycle_resources WHERE resource_key = ?", ("agent-home:foo",))
    home.rename(tmp_path / "original-home")

    def home_check():
        report = app.handle("agent.readiness", {"name": "foo", "harness": "claude", "role": "developer"})
        return next(check for check in report["checks"] if check["name"] == "home")

    before = home_check()
    assert before["status"] == "blocked"
    assert not home.exists()
    command = shlex.split(before["action"].split("`")[1])
    assert command == ["mobe", "agent", "start", "claude", "--name", "foo"]
    result = app.handle("agent.start", {"harness": command[3], "name": command[5]})
    assert result["accepted"] and len(launcher.launches) == 1
    assert registry.home_receipt(agent.actor).entity_token == agent.entity_token
    assert app.agents.require("foo").uri == agent.uri
    assert home_check()["status"] == "pass"
    source = AppSourceHost(app)
    admitted = replace(source.describe("foo"), headless=True)
    check_agent(admitted, to="other-node", node_id=source.node_id)


def _template_rules() -> tuple[list[str], list[str]]:
    allow, deny = load_worker_channel_template("managed-worker").member_rules()
    return list(allow), list(deny)


def _started_with_template(app: Any) -> Any:
    _start(app)
    _runtime, _agent, cell = _cell(app, "foo")
    allow, deny = _template_rules()
    wait_until(
        lambda: (member := _member(app, cell.cell_id)) is not None
        and member.policy_digest == _digest(allow, deny),
        timeout=15.0,
    )
    return cell


def _manager_healthy(app: Any) -> None:
    manager = app._lifecycle_manager
    assert manager.crashed is False, manager.last_error


def _stop_and_start_accepted(app: Any) -> None:
    stopped = app.handle("agent.stop", {"name": "foo"})
    assert stopped["ok"] is True, stopped
    _start(app)
    rows = _rows(app, "foo")
    assert len(rows) == 1 and rows[0].running


def test_a_policy_edit_through_the_real_manager_restarts_in_place(real_rig: Any) -> None:
    app, launcher = real_rig
    cell = _started_with_template(app)
    allow, deny = _template_rules()

    revised = _set_rules(app, "foo", allow=allow, deny=[*deny, _EXTRA_DENY])
    expected = _digest(allow, [*deny, _EXTRA_DENY])
    wait_until(lambda: _member(app, cell.cell_id).policy_digest == expected, timeout=30.0)

    _manager_healthy(app)
    rows = _rows(app, "foo")
    assert len(rows) == 1 and rows[0].harness_id == "claude:foo" and rows[0].running
    assert launcher.launches[-1][1]["disallowedTools"][-1] == _EXTRA_DENY
    snapshot = app._cell_reconcile_coordinator.snapshot(revised.cell_id)
    assert snapshot.state is CellReconcileState.ACTIVE
    _stop_and_start_accepted(app)
    _manager_healthy(app)


def test_a_refused_apply_through_the_real_manager_rolls_back(real_rig: Any) -> None:
    app, launcher = real_rig
    cell = _started_with_template(app)
    allow, deny = _template_rules()

    _set_rules(app, "foo", allow=[*allow, REFUSE_RULE], deny=deny)
    wait_until(
        lambda: app._cell_reconcile_coordinator.snapshot(cell.cell_id).state
        is CellReconcileState.DEGRADED,
        timeout=30.0,
    )

    _manager_healthy(app)
    member = _member(app, cell.cell_id)
    assert member.policy_digest == _digest(allow, deny)
    assert member.running is True
    rows = _rows(app, "foo")
    assert len(rows) == 1 and rows[0].running
    assert REFUSE_RULE not in launcher.launches[-1][1]["allowedTools"]
    _stop_and_start_accepted(app)
    _manager_healthy(app)


def test_a_failed_model_restart_relaunches_the_running_model(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, launcher = real_rig
    cell = _started_with_template(app)
    _allow, deny = _template_rules()
    monkeypatch.setattr(
        launcher, "never_ready", lambda spec, _options: spec.model == "claude-other-model"
    )
    runtime, agent, current = _cell(app, "foo")
    members = current.param("cell.members")
    members[agent.uri] = {**members[agent.uri], "model": "claude-other-model"}
    params = {key: current.param(key) for key in current.params}
    runtime.update(cell.cell_id, params={**params, "cell.members": members},
                   expect_revision=current.revision)
    wait_until(
        lambda: (member := _member(app, cell.cell_id)).last_error is not None
        and member.running is True,
        timeout=30.0,
    )

    _manager_healthy(app)
    assert app._cell_reconcile_coordinator.snapshot(cell.cell_id).state is (
        CellReconcileState.DEGRADED
    )
    relaunched = launcher.launches[-1]
    assert relaunched[0].model != "claude-other-model"
    assert relaunched[1] is not None and relaunched[1]["disallowedTools"] == deny
    rows = _rows(app, "foo")
    assert len(rows) == 1 and rows[0].running
    desired = [spec for spec in app.desired_state.load().harnesses if spec.name == "foo"]
    assert len(desired) == 1 and desired[0].model != "claude-other-model"


def test_a_kind_mismatch_stops_nothing_and_a_revert_recovers(real_rig: Any) -> None:
    app, launcher = real_rig
    cell = _started_with_template(app)
    app._cell_reconcile_barrier.close()
    try:
        select_model(app, {"name": "foo"}, "codex", MODEL)
        _set_rules(app, "foo")
    finally:
        app._cell_reconcile_barrier.open()
    nudge_member_reconcile(app, "foo")
    wait_until(
        lambda: "the document names codex" in (_member(app, cell.cell_id).last_error or ""),
        timeout=30.0,
    )

    _manager_healthy(app)
    assert len(launcher.launches) == 1 and launcher.launches[0][2].running is True
    rows = _rows(app, "foo")
    assert len(rows) == 1 and rows[0].running
    assert any(spec.name == "foo" for spec in app.desired_state.load().harnesses)

    allow, deny = _template_rules()
    app._cell_reconcile_barrier.close()
    try:
        select_model(app, {"name": "foo"}, "claude", MODEL)
        _set_rules(app, "foo", allow=allow, deny=deny)
    finally:
        app._cell_reconcile_barrier.open()
    nudge_member_reconcile(app, "foo")
    wait_until(
        lambda: app._cell_reconcile_coordinator.snapshot(cell.cell_id).state
        is CellReconcileState.ACTIVE
        and _member(app, cell.cell_id).policy_digest == _digest(allow, deny),
        timeout=30.0,
    )
    rows = _rows(app, "foo")
    assert len(rows) == 1 and rows[0].running


def _start_without_cell_policy(
    app: Any,
    monkeypatch: pytest.MonkeyPatch,
    *,
    before_seed: Callable[[], None] | None = None,
) -> None:
    app.agents.create("foo", preferred_harness="claude")
    with monkeypatch.context() as unseeded:
        unseeded.setattr(cell_agents, "SEED_HARNESS", "seeding-disabled")
        _start(app)
    runtime, agent, cell = _cell(app, "foo")
    member = cell.param("cell.members")[agent.uri]
    assert member["model"] == MODEL and "allow" not in member and "deny" not in member
    if before_seed is not None:
        wait_until(
            lambda: (current := _member(app, cell.cell_id)) is not None
            and current.phase is ReconcileMemberPhase.READY
            and current.policy_digest is None,
            timeout=15.0,
        )
        before_seed()
    assert app._agent_cell_registrar.seed_for_launch(agent.actor, "claude") == cell_agents.RECORDED


def test_a_refused_first_ensure_relaunches_what_ran_and_an_operator_start_reads_the_rules(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, launcher = real_rig
    refuse = {"on": True}
    monkeypatch.setattr(
        launcher, "never_ready", lambda _spec, options: refuse["on"] and options is not None
    )
    _start_without_cell_policy(app, monkeypatch)
    cell = _cell(app, "foo")[2]
    wait_until(
        lambda: (member := _member(app, cell.cell_id)) is not None
        and member.last_error is not None
        and member.running is True,
        timeout=30.0,
    )
    _manager_healthy(app)
    assert launcher.launches[-1][1] is None
    rows = _rows(app, "foo")
    assert len(rows) == 1 and rows[0].running
    assert any(spec.name == "foo" for spec in app.desired_state.load().harnesses)
    settled = len(launcher.launches)
    time.sleep(1.5)
    assert len(launcher.launches) == settled

    refuse["on"] = False
    _stop_and_start_accepted(app)
    allow, deny = _template_rules()
    wait_until(
        lambda: _member(app, cell.cell_id).policy_digest == _digest(allow, deny)
        and app._cell_reconcile_coordinator.snapshot(cell.cell_id).state
        is CellReconcileState.ACTIVE,
        timeout=30.0,
    )
    assert launcher.launches[-1][1] is not None
    assert launcher.launches[-1][1]["disallowedTools"] == deny
    _manager_healthy(app)


def test_a_model_restart_that_never_becomes_ready_keeps_the_agent_up(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, launcher = real_rig
    app.agents.create("foo", preferred_harness="agy")
    started = app.handle(
        "agent.start", {"name": "foo", "harness": "agy", "cwd": app.test_workspace}
    )
    assert started["ok"] is True
    assert cell_runtime(app) is not None
    app._agent_cell_registrar.settle("foo")
    runtime, agent, current = _cell(app, "foo")
    params = {key: current.param(key) for key in current.params}
    params["cell.members"] = {agent.uri: {"kind": "agy"}}
    cell = runtime.update(
        current.cell_id, params=params, expect_revision=current.revision
    )
    wait_until(
        lambda: (snapshot := app._cell_reconcile_coordinator.snapshot(cell.cell_id)) is not None
        and snapshot.state is CellReconcileState.ACTIVE,
        timeout=15.0,
    )
    monkeypatch.setattr(launcher, "never_ready", lambda _spec, _options: True)
    runtime, agent, current = _cell(app, "foo")
    members = dict(current.param("cell.members") or {})
    members[agent.uri] = {**members[agent.uri], "model": "other-model"}
    params = {key: current.param(key) for key in current.params}
    runtime.update(cell.cell_id, params={**params, "cell.members": members},
                   expect_revision=current.revision)
    wait_until(lambda: "rollback failed" in (_member(app, cell.cell_id).last_error or ""),
               timeout=30.0)

    _manager_healthy(app)
    assert launcher.launches[-1][0].model != "other-model"
    rows = _rows(app, "foo")
    assert len(rows) == 1 and rows[0].running
    desired = [spec for spec in app.desired_state.load().harnesses if spec.name == "foo"]
    assert len(desired) == 1 and desired[0].model != "other-model"


def _note(app: Any, text: str) -> Any:
    runtime, _agent, cell = _cell(app, "foo")
    current = {key: cell.param(key) for key in cell.params}
    return runtime.update(cell.cell_id, params={**current, "cell.note": text},
                          expect_revision=cell.revision)


def _mismatch_at(app: Any, cell_id: str, revision: int) -> bool:
    member = _member(app, cell_id)
    snapshot = app._cell_reconcile_coordinator.snapshot(cell_id)
    return (
        snapshot is not None
        and snapshot.revision >= revision
        and member is not None
        and member.phase is ReconcileMemberPhase.FAILED
        and member.last_error == "config-digest-mismatch"
    )


def test_a_persistent_digest_difference_restarts_once_per_desired_digest(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, launcher = real_rig
    monkeypatch.setattr(app.launch_digests, "read", lambda *_a: "f" * 64)
    _start(app)
    cell = _cell(app, "foo")[2]
    wait_until(lambda: _mismatch_at(app, cell.cell_id, cell.revision), timeout=15.0)
    assert len(launcher.launches) == 2

    for index in range(3):
        noted = _note(app, f"unrelated-{index}")
        wait_until(lambda: _mismatch_at(app, noted.cell_id, noted.revision), timeout=15.0)
        assert len(launcher.launches) == 2

    allow, deny = _template_rules()
    edited = _set_rules(app, "foo", allow=allow, deny=[*deny, _EXTRA_DENY])
    wait_until(lambda: _mismatch_at(app, edited.cell_id, edited.revision)
               and len(launcher.launches) == 3, timeout=15.0)
    noted = _note(app, "unrelated-after-edit")
    wait_until(lambda: _mismatch_at(app, noted.cell_id, noted.revision), timeout=15.0)
    assert len(launcher.launches) == 3
    assert sum(1 for _spec, _options, process in launcher.launches if process.running) == 1
    _manager_healthy(app)


def _wrong_digest(app: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """While on, every launch carries a digest that is not the desired one."""

    fault = {"on": True}
    read = app.launch_digests.read
    monkeypatch.setattr(
        app.launch_digests, "read", lambda *args: "f" * 64 if fault["on"] else read(*args)
    )
    return fault


def _restarted_mid_effect_becomes_active(
    app: Any, fault: dict[str, bool], held: threading.Event, release: threading.Event
) -> None:
    try:
        _start(app)
        wait_until(held.is_set, timeout=30.0)
        fault["on"] = False
        _stop_and_start_accepted(app)
    finally:
        release.set()
    cell = _cell(app, "foo")[2]
    allow, deny = _template_rules()
    wait_until(
        lambda: app._cell_reconcile_coordinator.snapshot(cell.cell_id).state
        is CellReconcileState.ACTIVE
        and _member(app, cell.cell_id).policy_digest == _digest(allow, deny),
        timeout=30.0,
    )
    _manager_healthy(app)


def test_an_operator_restart_while_an_ensure_is_in_flight_is_rechecked_when_it_settles(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _launcher = real_rig
    fault = _wrong_digest(app, monkeypatch)
    held, release = threading.Event(), threading.Event()
    assert cell_runtime(app) is not None
    effects = app._cell_reconcile_effects
    execute = effects._execute_own

    def execute_own(intent: Any, harnesses: Any, own: Any) -> Any:
        completion = execute(intent, harnesses, own)
        if intent.action is MemberEffectAction.ENSURE and not held.is_set():
            held.set()
            release.wait(30.0)
        return completion

    monkeypatch.setattr(effects, "_execute_own", execute_own)
    _restarted_mid_effect_becomes_active(app, fault, held, release)


def test_an_operator_restart_during_reconciles_own_launch_is_rechecked(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _launcher = real_rig
    fault = _wrong_digest(app, monkeypatch)
    held, release = threading.Event(), threading.Event()
    start = app._ipc_lifecycle_start
    caller = threading.current_thread()

    def lifecycle_start(method: str, params: Any, **kwargs: Any) -> Any:
        started = start(method, params, **kwargs)
        if threading.current_thread() is not caller and not held.is_set():
            held.set()
            release.wait(30.0)
        return started

    monkeypatch.setattr(app, "_ipc_lifecycle_start", lifecycle_start)
    _restarted_mid_effect_becomes_active(app, fault, held, release)
