# Decision record (file header; no inline comments by repository rule):
# - The first cases use the real lifecycle manager, harness actor, journal and
#   cell worker port of a composed application.  Only the program itself is a
#   stand-in; its launcher runs inside the application's own guard, as
#   ``HarnessLauncher`` does.
# - The connector cases use the real ``HarnessLauncher`` and connector.
# - Every refusal has a second half in which the same start succeeds, so a fence
#   that refuses everything fails here too.
"""Nobody but the move itself starts an agent while the fence is taken."""

from __future__ import annotations

import inspect
from collections.abc import Iterator
from functools import partial
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.application.wiring import transport
from mobe.core.app.application.wiring.delivery_hooks import (
    python_worker_delivery_gate,
    recorded_codex_versions,
)
from mobe.core.app.composition.cells.reconcile import (
    AppLocalMemberFacts,
    AppMemberEffectPort,
)
from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.app.terminals.move_fence import AgentMoving, MoveFence
from mobe.core.domain.cells.reconcile import MemberEffectAction
from mobe.core.domain.cells.reconcile.effects import MemberEffectIntent, ReconcileFence
from mobe.core.engine.teleport.wiring import source_ops
from mobe.core.runtime.harness import HarnessLauncher
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ipc_errors
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.daemon.harnesses.interactive.claude_connector.test_production import (
    rig as rig,
)
from tests.daemon.inbox.authority.full_writer.support import authority as authority
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)

MOVE_ID = "teleport-resume:known"


@pytest.fixture
def stopped(real_rig: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Agent ``foo``, started, seen by the cell worker, fenced, then stopped."""

    app, launcher = real_rig
    launch = launcher.start

    def guarded(spec: HarnessLaunchSpec) -> Any:
        with app._guard_harness_start(spec):
            return launch(spec)

    monkeypatch.setattr(launcher, "start", guarded)
    started = app.handle(
        "agent.start",
        {"mode": "headless", "harness": "claude", "name": "foo", "cwd": app.test_workspace},
    )
    assert started["ok"] is True
    (spec,) = app.desired_state.load().harnesses
    agent = app.agents.require("foo")
    port = AppMemberEffectPort(app, facts_port=AppLocalMemberFacts(app))
    intent = MemberEffectIntent(
        fence=ReconcileFence(agent.cell_id, "epoch", 1, agent.uri),
        attempt_id="attempt-1",
        agent_id=agent.agent_id,
        action=MemberEffectAction.ENSURE,
    )
    assert port._own_harness(intent) is not None
    fence = app._teleport_fence()
    fence.take(app, "foo")
    source_ops.quiesce(app, "foo", spec.harness, "op-stop", None)
    assert app.desired_state.load().harnesses == ()
    yield SimpleNamespace(
        app=app, launcher=launcher, spec=spec, port=port, intent=intent, fence=fence
    )
    port.close()


def _by_request(rig: Any, **params: Any) -> None:
    rig.app._ipc_lifecycle_start(
        "lifecycle.start",
        {**rig.spec.to_json(), "provider": rig.spec.harness, **params},
    )


def _by_cell_worker(rig: Any) -> None:
    own = rig.port._own_harness(rig.intent)
    assert own is not None
    rig.port._own_start(own, own.running_spec)


@pytest.mark.parametrize("start", [_by_request, _by_cell_worker])
def test_a_start_is_refused_until_the_fence_is_released(stopped: Any, start: Any) -> None:
    with pytest.raises(DaemonRequestError, match="being moved to another machine") as caught:
        start(stopped)
    assert caught.value.code == ipc_errors.AGENT_MIGRATION_BUSY
    assert len(stopped.launcher.launches) == 1
    assert stopped.app.desired_state.load().harnesses == ()
    stopped.fence.release("foo")
    start(stopped)
    assert len(stopped.launcher.launches) == 2


def test_the_launcher_refuses_a_start_that_skips_the_lifecycle(stopped: Any) -> None:
    with pytest.raises(AgentMoving):
        stopped.launcher.start(stopped.spec)
    assert len(stopped.launcher.launches) == 1


def test_an_operation_id_sent_in_a_request_does_not_open_the_fence(stopped: Any) -> None:
    app = stopped.app
    own = LifecycleOperation.create(MOVE_ID, app._lifecycle_spec(stopped.spec))
    stopped.fence.let_pass("foo", own)
    with pytest.raises(DaemonRequestError, match="being moved to another machine"):
        _by_request(stopped, operationId=MOVE_ID)
    assert len(stopped.launcher.launches) == 1


def test_the_restart_of_the_move_passes_both_checks(stopped: Any) -> None:
    source_ops.restart(
        stopped.app,
        stopped.spec.to_json(),
        MOVE_ID,
        partial(stopped.fence.let_pass, "foo"),
    )
    assert len(stopped.launcher.launches) == 2
    assert [row.name for row in stopped.app.desired_state.load().harnesses] == ["foo"]
    with pytest.raises(AgentMoving):
        stopped.launcher.start(stopped.spec)


def _connector_app(rig: Any) -> Any:
    return SimpleNamespace(
        desired_state=rig.desired,
        agents=SimpleNamespace(get=lambda _name: SimpleNamespace(entity_token="t")),
    )


def test_take_is_refused_while_the_connector_launches(rig: Any) -> None:
    app, fence = _connector_app(rig), MoveFence()
    _connector, launcher = rig.boot()
    launcher._start_guard = partial(fence.starting, app)
    run_terminal = rig.host.ensure_running_and_run_terminal
    refused = []

    def during_launch(argv: Any, **kwargs: Any) -> Any:
        with pytest.raises(AgentMoving, match="is being started right now") as caught:
            fence.take(app, "worker")
        refused.append(caught.value)
        return run_terminal(argv, **kwargs)

    rig.host.ensure_running_and_run_terminal = during_launch
    launcher.start(rig.spec)
    assert len(refused) == 1 and len(rig.host.launches) == 1
    fence.take(app, "worker")
    with pytest.raises(AgentMoving):
        launcher.start(rig.spec)
    assert len(rig.host.launches) == 1


@pytest.mark.parametrize("headless", [True, False])
@pytest.mark.parametrize("harness", ["claude", "codex", "pi", "agy"])
def test_every_launch_asks_the_guard_first(harness: str, headless: bool) -> None:
    asked = []

    def refuse(spec: HarnessLaunchSpec) -> Any:
        asked.append(spec)
        raise AgentMoving("closed")

    launcher = HarnessLauncher(
        start_guard=refuse,
        actor_host_fallback=standalone_actor_host_registry,
        python_delivery_gate=python_worker_delivery_gate,
        recorded_codex_versions=recorded_codex_versions,
    )
    spec = HarnessLaunchSpec(harness, "worker", headless)
    for start in (launcher.start, partial(launcher.start_with_observer, on_created=None)):
        with pytest.raises(AgentMoving, match="closed"):
            start(spec)
    assert asked == [spec, spec]


def test_the_application_gives_its_launcher_the_guard() -> None:
    assert "start_guard=self._guard_harness_start" in inspect.getsource(transport)


def test_a_left_copy_stays_closed_until_it_is_deleted() -> None:
    record = SimpleNamespace(entity_token="old")
    app = SimpleNamespace(
        agents=SimpleNamespace(get=lambda _name: record),
        desired_state=SimpleNamespace(
            load=lambda: SimpleNamespace(lifecycle_receipts=(), lifecycle_resources=())
        ),
    )
    fence, spec = MoveFence(), HarnessLaunchSpec("claude", "w1", False)
    fence.take(app, "w1")
    fence.keep_closed(app, "w1")
    with pytest.raises(AgentMoving, match="look at the other machine first"):
        with fence.starting(app, spec):
            pass
    record.entity_token = "new"
    with fence.starting(app, spec):
        pass
    fence.take(app, "w1")
