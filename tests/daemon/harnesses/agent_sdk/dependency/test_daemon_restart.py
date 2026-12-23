"""A daemon restart whose Agent has to wait for the SDK download (#2237).

Production lifecycle coordinator, boot restore and member reconcile together:
the Agent keeps its launch intent while it waits, comes up by itself, and its
cell member leaves the failed state without an operator start.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.cli.commands.daemon.top import _top_state_label
from mobe.core.app.composition.cells.reconcile import (
    AppMemberEffectPort,
    recheck_started_members,
)
from mobe.core.app.lifecycle_manager import _LifecycleStore
from mobe.core.app.runtime import ReconcileSummary
from mobe.core.domain.cells.reconcile import (
    DesiredMemberSpec,
    DictLocalMemberFacts,
    MemberEffectAction,
    MemberEffectIntent,
    ReconcileFence,
    ReconcileMemberKey,
    ReconcileMemberPhase,
)
from mobe.core.edge.adapters.harness.agent_sdk.interface import AgentSdkDependencyPending
from mobe.kernel import ReadinessReport
from tests.daemon.application.actors.harness_args_lifecycle.test_own_member_restore import (
    _settled,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    _cell,
    _digest,
    _member,
    _rows,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    _manager_healthy,
    _shut_down,
    _started_with_template,
    _template_rules,
    real_rig as real_rig,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_restart_keeps_intent import (
    _boot,
    _durable_rows,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)

_PENDING = "正在下载依赖 claude-agent-sdk 1.2.3，完成后自动启动"


class _Waiting:
    """A booted daemon whose only Agent waits for its SDK until ``downloaded``."""

    def __init__(self, rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        app, _launcher = rig
        _started_with_template(app)
        self.app, self.launcher, self.close = _boot(_shut_down(app), monkeypatch)
        self.downloaded = threading.Event()
        monkeypatch.setattr(self.launcher, "prepare_start", self._prepare, raising=False)

    def _prepare(self, _spec: Any, wait_seconds: float) -> bool:
        if self.downloaded.wait(min(wait_seconds, 0.1)):
            return wait_seconds > 0
        raise AgentSdkDependencyPending(_PENDING)

    def tick(self) -> None:
        self.app._harnesses.reconcile()
        outcome = ReconcileSummary(
            harness_restarts=0, inbox_results=0,
            harness_readiness=self.app._harnesses.drain_readiness_reports()
        )
        self.app._record_maintenance_outcome(time.monotonic(), outcome, (), 0, ())

    def come_up(self) -> None:
        """Finish the download, start the Agent and use up its readiness report."""

        def running() -> bool:
            self.tick()
            [row] = _rows(self.app, "foo")
            return row.running

        self.downloaded.set()
        wait_until(running, timeout=30.0)
        self.tick()

    def restore(self) -> Any:
        self.app._restore_harnesses()
        return _cell(self.app, "foo")[2]

    def member_failed(self, cell: Any) -> bool:
        member = _member(self.app, cell.cell_id)
        return member is not None and member.phase is ReconcileMemberPhase.FAILED


@pytest.fixture(name="waiting")
def _waiting(real_rig: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Waiting]:
    rig = _Waiting(real_rig, monkeypatch)
    yield rig
    rig.close()


def _when_a_member_effect_failed(
    monkeypatch: pytest.MonkeyPatch, owner: type, name: str, then: Callable[[], None]
) -> threading.Event:
    """Run ``then`` once, right before ``owner.name`` handles the first failure."""

    done = threading.Event()
    original = getattr(owner, name)

    def observed(self: Any, *args: Any, **kwargs: Any) -> Any:
        completion = args[0] if args else None
        succeeded = kwargs.get("succeeded", getattr(completion, "succeeded", True))
        if not succeeded and not done.is_set():
            then()
            done.set()
        return original(self, *args, **kwargs)

    monkeypatch.setattr(owner, name, observed)
    return done


def test_a_member_that_starts_while_its_failure_is_stored_recovers(
    waiting: _Waiting, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = _when_a_member_effect_failed(
        monkeypatch, _LifecycleStore, "complete_cell_member_effect", waiting.come_up
    )
    cell = waiting.restore()
    wait_until(started.is_set, timeout=30.0)
    wait_until(
        lambda: _settled(waiting.app, cell.cell_id, _digest(*_template_rules())), timeout=15.0
    )
    assert len(waiting.launcher.launches) == 1


def test_a_member_that_starts_while_it_is_registered_recovers(
    waiting: _Waiting, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    actor = waiting.app._harnesses.actor
    read = actor.read_harness
    note = AppMemberEffectPort._note_self_starting
    noting = threading.local()

    def read_harness(harness_id: str) -> Any:
        row = read(harness_id)
        if getattr(noting, "active", False) and not started.is_set():
            waiting.come_up()
            started.set()
        return row

    def note_self_starting(self: Any, intent: Any) -> Any:
        noting.active = True
        try:
            return note(self, intent)
        finally:
            noting.active = False

    monkeypatch.setattr(actor, "read_harness", read_harness)
    monkeypatch.setattr(AppMemberEffectPort, "_note_self_starting", note_self_starting)
    cell = waiting.restore()
    wait_until(started.is_set, timeout=30.0)
    wait_until(
        lambda: _settled(waiting.app, cell.cell_id, _digest(*_template_rules())), timeout=15.0
    )
    assert len(waiting.launcher.launches) == 1


def test_an_ordinary_failure_beside_a_running_agent_is_not_tried_again(
    waiting: _Waiting, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts: list[Any] = []

    def refuse(_self: Any, intent: Any, *_args: Any) -> Any:
        attempts.append(intent)
        if len(attempts) == 1:
            waiting.come_up()
        raise RuntimeError("the policy cannot be read")

    monkeypatch.setattr(AppMemberEffectPort, "_execute_own", refuse)
    cell = waiting.restore()
    wait_until(lambda: waiting.member_failed(cell), timeout=30.0)
    until = time.monotonic() + 1.0
    while time.monotonic() < until:
        waiting.tick()
    [row] = _rows(waiting.app, "foo")
    assert row.running
    assert waiting.member_failed(cell)
    assert len(attempts) == 1


def test_a_declared_member_that_started_by_itself_is_named_in_the_recheck() -> None:
    row = SimpleNamespace(running=False, awaits_dependency=True)
    failed = threading.Event()
    rechecked: list[tuple[str, ...]] = []

    def refuse(_spec: Any) -> bool:
        raise RuntimeError(_PENDING)

    agent = SimpleNamespace(
        actor="foo", uri="agent:owner:mac:foo", cell_id="c.foo", agent_id="a.foo"
    )
    app = SimpleNamespace(
        agents=SimpleNamespace(get=lambda _name: agent, list=lambda **_options: (agent,)),
        state_db=None,
        _harnesses=SimpleNamespace(
            start=refuse, actor=SimpleNamespace(read_harness=lambda _harness_id: row)
        ),
        _cell_runtime=SimpleNamespace(lookup=lambda cell_id: cell_id),
        _cell_reconcile_coordinator=SimpleNamespace(
            on_index=lambda _cells, recheck=(): rechecked.append(recheck),
            complete_effect=lambda _completion: failed.set(),
        ),
    )
    effects = AppMemberEffectPort(app, facts_port=DictLocalMemberFacts({}))
    effects.bind_coordinator(app._cell_reconcile_coordinator)
    app._cell_reconcile_effects = effects
    spec = DesiredMemberSpec(
        key=ReconcileMemberKey(agent.agent_id, "w1"), role="harness", harness="claude",
        model=None, model_vendor=None, cwd="/tmp", command=("/usr/bin/claude",), args=(),
        approval=None, env_ref=None, config_digest="d",
    )
    fence = ReconcileFence(agent.cell_id, "e1", 1, "w1")
    try:
        effects.submit(
            MemberEffectIntent(fence, "a1", agent.agent_id, MemberEffectAction.ENSURE, spec)
        )
        assert failed.wait(5.0)
    finally:
        effects.close()
    assert rechecked == []
    report = ReadinessReport("connector-up", "ready", f"claude:{spec.launch_member_name}")
    recheck_started_members(app, (report, report))
    assert rechecked == [("w1",)]


def test_a_model_edited_while_down_is_applied_although_the_first_start_waited(
    waiting: _Waiting,
) -> None:
    booted = waiting.app
    runtime, agent, cell = _cell(booted, "foo")
    members = dict(cell.param("cell.members") or {})
    members[agent.uri] = {**members.get(agent.uri, {}), "model": "opus"}
    current = {key: cell.param(key) for key in cell.params}
    runtime.update(
        cell.cell_id, params={**current, "cell.members": members}, expect_revision=cell.revision
    )
    waiting.restore()
    wait_until(lambda: waiting.member_failed(cell), timeout=30.0)
    waiting.downloaded.set()

    def recovered() -> bool:
        waiting.tick()
        return _settled(booted, cell.cell_id, _digest(*_template_rules()))

    wait_until(recovered, timeout=30.0)
    assert waiting.launcher.launches[-1][0].model == "opus"
    assert sum(launch[2].running for launch in waiting.launcher.launches) == 1


def test_agent_waiting_for_its_sdk_after_a_restart_comes_up_by_itself(
    waiting: _Waiting,
) -> None:
    booted, relauncher = waiting.app, waiting.launcher
    cell = waiting.restore()
    wait_until(lambda: waiting.member_failed(cell), timeout=30.0)
    assert _PENDING in _member(booted, cell.cell_id).last_error
    [row] = _rows(booted, "foo")
    assert (row.running, row.state) == (False, "retrying")
    assert row.error == _PENDING
    [connector] = booted.handle("ps", {})["connectors"]
    assert (connector["state"], connector["error"]) == ("retrying", _PENDING)
    [top] = booted.handle("top.snapshot", {})["actors"]
    assert _top_state_label(top, 0) == f"× stopped: {_PENDING}"
    [listed] = booted.handle("agent.list", {})["agents"]
    assert listed["startupFailure"]["message"] == (
        "正在下载依赖 claude-agent-sdk，完成后自动启动；进度见 mobe agent top"
    )
    assert [item.status for item in _durable_rows(booted)] == ["running"]
    assert relauncher.launches == []

    waiting.downloaded.set()
    expected = _digest(*_template_rules())

    def recovered() -> bool:
        waiting.tick()
        return _settled(booted, cell.cell_id, expected)

    wait_until(recovered, timeout=30.0)
    assert len(relauncher.launches) == 1
    assert [item.status for item in _durable_rows(booted)] == ["running"]
    assert booted._harnesses.drain_failed_events() == ()
    _manager_healthy(booted)
