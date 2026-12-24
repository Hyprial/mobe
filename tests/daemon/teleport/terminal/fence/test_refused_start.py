# Decision record (file header; no inline comments by repository rule):
# - The composed application of ``test_start_fence`` is used: real registry,
#   lifecycle manager, harness actor and cell worker port.
# - Every refusal is followed by the same start with the fence released.  It must
#   then make the change whose absence was asserted, so a start that never came
#   that far cannot pass.
"""A start refused because of a move changes nothing and leaves nothing behind."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.application.actors import lifecycle_ops
from mobe.core.app.terminals.move_fence import AgentMoving
from mobe.core.domain.cells.reconcile import (
    DesiredMemberSpec,
    MemberEffectAction,
    ReconcileMemberKey,
)
from mobe.core.domain.pac.actors.coordinator import LaunchSpec
from mobe.core.domain.pac.actors.daemon import DaemonActorRuntime
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)

from .test_start_fence import stopped as stopped

MOVING = "being moved to another machine"


def _launch_facts(app: Any) -> tuple[Any, ...]:
    agent = app.agents.require("foo")
    return agent.cwd, agent.preferred_harness, agent.provider, agent.model, dict(agent.capabilities)


def _start_in(app: Any, cwd: Path) -> Any:
    return app.handle(
        "agent.start",
        {"mode": "headless", "harness": "claude", "name": "foo", "cwd": str(cwd)},
    )


def test_a_refused_agent_start_leaves_the_record_alone(stopped: Any, tmp_path: Path) -> None:
    app, other = stopped.app, tmp_path / "other"
    other.mkdir()
    before = _launch_facts(app)
    with pytest.raises(DaemonRequestError, match=MOVING) as caught:
        _start_in(app, other)
    assert caught.value.code == ipc_errors.AGENT_MIGRATION_BUSY
    assert _launch_facts(app) == before
    stopped.fence.release("foo")
    assert _start_in(app, other)["ok"] is True
    assert Path(app.agents.require("foo").cwd).resolve() == other.resolve()


def test_a_refused_start_touches_no_home_policy_or_session(
    stopped: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = stopped.app
    agent = app.agents.require("foo")
    app.agents.record_session_ref(agent.uri, agent.entity_token, "sess-1")
    touched: list[str] = []
    prepare, seed = app._prepare_managed_agent_home, lifecycle_ops.seed_launch_policy

    def prepared(record: Any) -> Any:
        touched.append("home")
        return prepare(record)

    def seeded(*args: Any) -> Any:
        touched.append("policy")
        with pytest.raises(AgentMoving, match="is being started right now"):
            stopped.fence.take(app, "foo")
        return seed(*args)

    def unreached(_operation: Any) -> None:
        raise DaemonRequestError(ipc_errors.DAEMON_START_FAILED, "reached the lifecycle")

    monkeypatch.setattr(app, "_prepare_managed_agent_home", prepared)
    monkeypatch.setattr(lifecycle_ops, "seed_launch_policy", seeded)
    monkeypatch.setattr(app, "_require_resumable_session", lambda _spec, _ref: None)
    params = {
        **stopped.spec.to_json(),
        "provider": "claude",
        "headless": False,
        "sessionRef": "sess-0",
    }
    with pytest.raises(DaemonRequestError, match=MOVING):
        app._ipc_lifecycle_start("lifecycle.start", params)
    assert touched == []
    assert app.agents.is_session_ref_retired(agent.uri, "sess-1") is False
    stopped.fence.release("foo")
    monkeypatch.setattr(app, "_run_lifecycle_operation", unreached)
    with pytest.raises(DaemonRequestError, match="reached the lifecycle"):
        app._ipc_lifecycle_start("lifecycle.start", params)
    assert set(touched) == {"home", "policy"}
    assert app.agents.is_session_ref_retired(agent.uri, "sess-1") is True


def test_a_refused_pac_start_prepares_nothing(stopped: Any, tmp_path: Path) -> None:
    cwd = tmp_path / "pac"
    launch = LaunchSpec("claude", None, None, str(cwd), (), cwd_policy="create")
    runtime = DaemonActorRuntime(stopped.app)
    marker = {"operation_id": "op-pac", "identity_marker": "pac:graph:worker:1:effect"}
    with pytest.raises(AgentMoving, match=MOVING):
        runtime.start("foo", launch, **marker)
    assert not cwd.exists()
    stopped.fence.release("foo")
    runtime.start("foo", launch, **marker)
    assert cwd.is_dir() and len(stopped.launcher.launches) >= 2


def _helper(rig: Any, action: MemberEffectAction) -> Any:
    spec = DesiredMemberSpec(
        key=ReconcileMemberKey(rig.intent.agent_id, "helper"),
        role="harness",
        harness="claude",
        model=None,
        model_vendor=None,
        cwd=rig.app.test_workspace,
        command=("/usr/bin/claude",),
        args=(),
        approval=None,
        env_ref=None,
        config_digest="digest-1",
        launch_member="helper",
    )
    return replace(
        rig.intent,
        fence=replace(rig.intent.fence, member="helper"),
        action=action,
        spec=spec,
        previous=spec if action is MemberEffectAction.POLICY_APPLY else None,
    )


@pytest.mark.parametrize(
    "action", [MemberEffectAction.ENSURE, MemberEffectAction.POLICY_APPLY]
)
def test_a_refused_restart_of_the_own_member_stops_nothing(
    stopped: Any, action: MemberEffectAction
) -> None:
    port, member = stopped.port, stopped.intent.fence.member
    stopped.fence.release("foo")
    stopped.app._ipc_lifecycle_start(
        "lifecycle.start", {**stopped.spec.to_json(), "provider": "claude"}
    )
    spec = replace(
        _helper(stopped, MemberEffectAction.ENSURE).spec,
        key=ReconcileMemberKey(stopped.intent.agent_id, member),
        launch_member=None,
    )
    change = replace(stopped.intent, action=action, spec=spec)
    slot = (stopped.intent.agent_id, member)
    running = stopped.launcher.launches[-1][2]
    assert len(stopped.launcher.launches) == 2 and running.running is True
    stopped.fence.take(stopped.app, "foo")
    port._drift_stopped.add(slot)
    refused = port._execute_intent(change)
    assert (refused.succeeded, refused.error_code) == (False, ipc_errors.AGENT_MIGRATION_BUSY)
    assert running.running is True and slot not in port._drift_exhausted
    stopped.fence.release("foo")
    port._drift_stopped.add(slot)
    port._execute_intent(change)
    assert running.running is False
    assert len(stopped.launcher.launches) >= 3


def _helper_launches(rig: Any) -> int:
    return sum(launch[0].member == "helper" for launch in rig.launcher.launches)


def test_a_refused_start_of_another_member_leaves_no_harness_record(stopped: Any) -> None:
    intent, actor = _helper(stopped, MemberEffectAction.ENSURE), stopped.app._harnesses.actor
    assert stopped.port._own_harness(intent) is None
    with pytest.raises(DaemonRequestError, match=MOVING) as caught:
        stopped.port._execute_intent(intent)
    assert caught.value.code == ipc_errors.AGENT_MIGRATION_BUSY
    assert "claude:helper" not in {row.harness_id for row in actor.read_harnesses()}
    stopped.fence.release("foo")
    stopped.port._execute_intent(intent)
    assert _helper_launches(stopped) == 1
    assert actor.read_harness("claude:helper").running is True


def test_a_refused_policy_change_leaves_the_other_member_running(stopped: Any) -> None:
    actor = stopped.app._harnesses.actor
    stopped.fence.release("foo")
    stopped.port._execute_intent(_helper(stopped, MemberEffectAction.ENSURE))
    stopped.fence.take(stopped.app, "foo")
    change = _helper(stopped, MemberEffectAction.POLICY_APPLY)
    with pytest.raises(DaemonRequestError, match=MOVING):
        stopped.port._execute_intent(change)
    assert actor.read_harness("claude:helper").running is True
    assert _helper_launches(stopped) == 1
    stopped.fence.release("foo")
    stopped.port._execute_intent(change)
    assert _helper_launches(stopped) >= 2
