"""A daemon restart whose Agent has to wait for the SDK download (#2237).

Production lifecycle coordinator, boot restore and member reconcile together:
the Agent keeps its launch intent while it waits, comes up by itself, and its
cell member leaves the failed state without an operator start.
"""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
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
from mobe.core.edge.adapters.harness.agent_sdk.dependency import AgentSdkDependencyFailed
from mobe.core.edge.adapters.harness.agent_sdk.interface import AgentSdkDependencyPending
from mobe.error.domain import DomainCommandError
from mobe.kernel.impl.contracts.daemon.ipc_errors import DaemonRequestError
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
_NOT_COMING = "下载依赖 claude-agent-sdk 1.2.3 失败，请手动启动：网络错误"
_INTERRUPTED = "上次启动时依赖 claude-agent-sdk 没有下载完，请手动启动"


def _edit_model(app: Any) -> None:
    runtime, agent, cell = _cell(app, "foo")
    members = dict(cell.param("cell.members") or {})
    members[agent.uri] = {**members.get(agent.uri, {}), "model": "opus"}
    current = {key: cell.param(key) for key in cell.params}
    runtime.update(
        cell.cell_id, params={**current, "cell.members": members}, expect_revision=cell.revision
    )


def _stop(app: Any) -> None:
    assert app.handle("agent.stop", {"name": "foo"})["ok"] is True


def _destroy(app: Any) -> None:
    preview = app.handle("agent.destroy.preview", {"name": "foo"})
    assert app.handle("agent.destroy", {"operationId": preview["operationId"]})["ok"] is True


class _Waiting:
    """A booted daemon whose only Agent waits for its SDK until ``downloaded``."""

    def __init__(self, rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        app, _launcher = rig
        _started_with_template(app)
        self.workspace = app.test_workspace
        self.app, self.launcher, self.close = _boot(_shut_down(app), monkeypatch)
        self.downloaded = threading.Event()
        self.exhausted = False
        self.asked = 0
        monkeypatch.setattr(self.launcher, "prepare_start", self._prepare, raising=False)

    def _prepare(self, _spec: Any, wait_seconds: float, before_download: Any) -> bool:
        self.asked += 1
        if self.downloaded.is_set():
            return False
        if before_download is not None and not self.exhausted:
            assert before_download(_INTERRUPTED)
        if self.downloaded.wait(min(wait_seconds, 0.1)):
            return wait_seconds > 0
        if self.exhausted:
            raise AgentSdkDependencyFailed(_NOT_COMING)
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


def _before_the_first_failed(
    monkeypatch: pytest.MonkeyPatch, owner: type, name: str, then: Callable[[], None]
) -> threading.Event:
    """Run ``then`` once, right before ``owner.name`` handles the first failure."""

    done = threading.Event()
    original = getattr(owner, name)

    def observed(self: Any, *args: Any, **kwargs: Any) -> Any:
        succeeded = kwargs.get("succeeded", getattr(args[-1], "succeeded", True) if args else True)
        if not succeeded and not done.is_set():
            then()
            done.set()
        return original(self, *args, **kwargs)

    monkeypatch.setattr(owner, name, observed)
    return done


def test_a_member_that_starts_while_its_failure_is_stored_recovers(
    waiting: _Waiting, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = _before_the_first_failed(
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
    started = _before_the_first_failed(
        monkeypatch, AppMemberEffectPort, "_note_self_starting", waiting.come_up
    )
    cell = waiting.restore()
    wait_until(started.is_set, timeout=30.0)
    wait_until(
        lambda: _settled(waiting.app, cell.cell_id, _digest(*_template_rules())), timeout=15.0
    )
    assert len(waiting.launcher.launches) == 1


def test_a_member_that_starts_before_anybody_reads_its_harness_recovers(
    waiting: _Waiting, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    start = waiting.app._ipc_lifecycle_start

    def lifecycle_start(*args: Any, **kwargs: Any) -> Any:
        try:
            return start(*args, **kwargs)
        except DaemonRequestError:
            if not started.is_set():
                waiting.come_up()
                started.set()
            raise

    monkeypatch.setattr(waiting.app, "_ipc_lifecycle_start", lifecycle_start)
    _edit_model(waiting.app)
    cell = waiting.restore()
    wait_until(started.is_set, timeout=30.0)

    def recovered() -> bool:
        waiting.tick()
        return _settled(waiting.app, cell.cell_id, _digest(*_template_rules()))

    wait_until(recovered, timeout=30.0)
    assert sum(launch[2].running for launch in waiting.launcher.launches) == 1
    assert [item.status for item in _durable_rows(waiting.app)] == ["running"]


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


@pytest.mark.parametrize("ended", ["stopped", "removed", "failed"])
def test_a_wait_that_ended_otherwise_is_not_taken_by_the_next_start(
    waiting: _Waiting, monkeypatch: pytest.MonkeyPatch, ended: str
) -> None:
    app = waiting.app
    cell = waiting.restore()
    wait_until(lambda: waiting.member_failed(cell), timeout=30.0)
    registered = app._cell_reconcile_effects._self_starting
    wait_until(lambda: "claude:foo" in registered, timeout=5.0)
    if ended == "failed":
        waiting.exhausted = True
        wait_until(lambda: (waiting.tick(), _rows(app, "foo")[0].state == "failed")[1], timeout=30.0)
        waiting.tick()
        assert registered == {}
        waiting.exhausted = False
    else:
        (_stop if ended == "stopped" else _destroy)(app)
    rechecks: list[tuple[str, ...]] = []
    on_index = app._cell_reconcile_coordinator.on_index

    def observed(cells: Any, *, recheck: tuple[str, ...] = ()) -> Any:
        rechecks.append(recheck)
        return on_index(cells, recheck=recheck)

    monkeypatch.setattr(app._cell_reconcile_coordinator, "on_index", observed)
    waiting.downloaded.set()
    start = {"name": "foo", "harness": "claude", "cwd": waiting.workspace}
    assert app.handle("agent.start", start)["ok"] is True
    [row] = _rows(app, "foo")
    assert row.running
    rechecks.clear()
    for _ in range(3):
        waiting.tick()
    assert (rechecks, registered) == ([], {})


def test_an_explicit_start_names_a_wait_of_its_own_and_its_retries_keep_it(
    waiting: _Waiting,
) -> None:
    app = waiting.app
    cell = waiting.restore()
    wait_until(lambda: waiting.member_failed(cell), timeout=30.0)
    [before] = _rows(app, "foo")
    with pytest.raises(DomainCommandError) as refused:
        app._harnesses.start(_durable_rows(app)[0])
    named = refused.value.deferred_start
    assert before.deferred_start not in (None, named)
    asked = waiting.asked
    wait_until(lambda: (waiting.tick(), waiting.asked > asked)[1], timeout=30.0)
    wait_until(lambda: _rows(app, "foo")[0].deferred_start == named is not None, timeout=5.0)


class _Declared:
    """One declared member whose starts fail with the errors in ``failures``.

    Its harness waits from the first start on, with other launch settings than
    the document has, so that every effect issues a start of its own.
    """

    def __init__(self, *failures: BaseException) -> None:
        self.failures = list(failures)
        self.starts = 0
        self.row: Any = None
        self.waiting_spec: Any = None
        self.failed: queue.Queue[Any] = queue.Queue()
        self.rechecked: list[tuple[str, ...]] = []
        self.before_failure: Callable[[], None] = lambda: None
        self.agent = SimpleNamespace(
            actor="foo", uri="agent:owner:mac:foo", cell_id="c.foo", agent_id="a.foo"
        )
        self.app = SimpleNamespace(
            agents=SimpleNamespace(
                get=lambda _name: self.agent, list=lambda **_options: (self.agent,)
            ),
            state_db=None,
            _harnesses=SimpleNamespace(
                start=self._refuse,
                actor=SimpleNamespace(
                    read_harness=lambda _harness_id: self.row,
                    projection=SimpleNamespace(
                        read_launch_spec=lambda _harness_id: self.waiting_spec
                    ),
                ),
            ),
            _cell_runtime=SimpleNamespace(lookup=lambda cell_id: cell_id),
            _cell_reconcile_coordinator=SimpleNamespace(
                on_index=lambda _cells, recheck=(): self.rechecked.append(recheck),
                complete_effect=self.failed.put,
            ),
        )
        self.effects = AppMemberEffectPort(self.app, facts_port=DictLocalMemberFacts({}))
        self.effects.bind_coordinator(self.app._cell_reconcile_coordinator)
        self.app._cell_reconcile_effects = self.effects
        self.spec = DesiredMemberSpec(
            key=ReconcileMemberKey(self.agent.agent_id, "w1"), role="harness", harness="claude",
            model=None, model_vendor=None, cwd="/tmp", command=("/usr/bin/claude",), args=(),
            approval=None, env_ref=None, config_digest="d",
        )

    @staticmethod
    def harness(deferred_start: str | None, *, running: bool = False) -> Any:
        return SimpleNamespace(
            running=running, starting=False, state=None if running else "retrying",
            awaits_dependency=not running, deferred_start=deferred_start,
            error=None if running else _PENDING,
        )

    def _refuse(self, spec: Any) -> bool:
        self.starts += 1
        self.row = self.harness("d1")
        self.waiting_spec = replace(spec, model="another")
        self.before_failure()
        raise self.failures.pop(0)

    def ensure(self, attempt_id: str) -> None:
        fence = ReconcileFence(self.agent.cell_id, "e1", 1, "w1")
        self.effects.submit(
            MemberEffectIntent(
                fence, attempt_id, self.agent.agent_id, MemberEffectAction.ENSURE, self.spec
            )
        )
        assert self.failed.get(timeout=5.0).attempt_id == attempt_id

    def tick(self) -> None:
        recheck_started_members(self.app)

    def come_up(self, deferred_start: str = "d1") -> None:
        self.row = self.harness(deferred_start, running=True)
        self.tick()


def _waits(deferred_start: str = "d1") -> DomainCommandError:
    return DomainCommandError("HARNESS_START_FAILED", _PENDING, deferred_start=deferred_start)


@pytest.fixture(name="declared")
def _declared() -> Iterator[Callable[..., _Declared]]:
    made: list[_Declared] = []

    def make(*failures: BaseException) -> _Declared:
        made.append(_Declared(*failures))
        return made[-1]

    yield make
    for item in made:
        item.effects.close()


def test_a_declared_member_that_started_by_itself_is_named_in_the_recheck(
    declared: Callable[..., _Declared],
) -> None:
    member = declared(_waits())
    spent = member.effects._drift_exhausted
    spent["a.foo", "w1"] = "d"
    member.ensure("a1")
    member.effects.close()
    member.tick()
    assert member.rechecked == []
    member.come_up()
    member.tick()
    assert member.rechecked == [("w1",)]
    assert spent == {}


def test_a_declared_member_already_running_when_its_wait_fails_is_rechecked(
    declared: Callable[..., _Declared],
) -> None:
    member = declared(_waits())
    member.before_failure = member.come_up
    member.ensure("a1")
    member.effects.close()
    assert member.rechecked == [("w1",)]


def test_an_ordinary_failure_while_its_harness_waits_is_not_registered(
    declared: Callable[..., _Declared],
) -> None:
    member = declared(DomainCommandError("HARNESS_START_FAILED", "exit 1"))
    spent = member.effects._drift_exhausted
    spent["a.foo", "w1"] = "d"
    member.ensure("a1")
    member.effects.close()
    assert member.effects._self_starting == {}
    assert spent == {("a.foo", "w1"): "d"}
    member.come_up()
    assert member.rechecked == []


@pytest.mark.parametrize(("second", "rechecks"), [("ordinary", []), ("waits", [("w1",)])])
def test_a_new_effect_drops_what_an_earlier_one_registered(
    declared: Callable[..., _Declared], second: str, rechecks: list[tuple[str, ...]]
) -> None:
    ordinary = DomainCommandError("HARNESS_START_FAILED", "exit 1")
    member = declared(_waits(), _waits() if second == "waits" else ordinary)
    member.ensure("a1")
    member.ensure("a2")
    member.effects.close()
    member.come_up()
    member.tick()
    assert member.rechecked == rechecks


def test_an_earlier_effect_does_not_take_the_entry_of_a_new_one(
    declared: Callable[..., _Declared],
) -> None:
    member = declared(_waits(), _waits())
    member.ensure("a1")
    member.ensure("a2")
    member.effects.close()
    member.row = member.harness("d1", running=True)
    assert member.effects.settle_self_starting(attempt_id="a1") == []
    assert member.effects.settle_self_starting(attempt_id="a2") == [("a.foo", "w1")]


def test_a_member_whose_harness_already_waits_is_left_to_that_start(
    declared: Callable[..., _Declared],
) -> None:
    member = declared(_waits())
    member.ensure("a1")
    member.waiting_spec = replace(member.waiting_spec, model=None)
    member.ensure("a2")
    member.effects.close()
    assert member.starts == 1
    member.come_up()
    assert member.rechecked == [("w1",)]


def test_a_member_does_not_reuse_a_waiting_start_for_a_different_model_vendor(
    declared: Callable[..., _Declared],
) -> None:
    member = declared(_waits(), _waits())
    member.spec = replace(member.spec, model="same-model", model_vendor="old-vendor")
    member.ensure("a1")
    assert member.starts == 1
    member.waiting_spec = replace(member.waiting_spec, model="same-model")

    member.spec = replace(member.spec, model_vendor="new-vendor")
    member.ensure("a2")

    assert member.starts == 2
    assert member.waiting_spec.model_provider == "new-vendor"


@pytest.mark.parametrize("ended", ["removed", "started anew", "failed"])
def test_an_entry_ends_with_the_wait_it_was_made_for(
    declared: Callable[..., _Declared], ended: str
) -> None:
    member = declared(_waits())
    member.ensure("a1")
    member.effects.close()
    if ended == "removed":
        member.row = None
    elif ended == "started anew":
        member.row = member.harness("d2")
    else:
        member.row.state, member.row.awaits_dependency = "failed", False
    member.tick()
    assert member.effects._self_starting == {}
    member.come_up()
    assert member.rechecked == []


def test_a_model_edited_while_down_is_applied_although_the_first_start_waited(
    waiting: _Waiting,
) -> None:
    booted = waiting.app
    _edit_model(booted)
    cell = waiting.restore()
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
    assert listed["runState"]["state"] == "starting"
    assert "正在下载依赖" in listed["startupFailure"]["message"]
    assert [item.status for item in _durable_rows(booted)] == ["failed"]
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
