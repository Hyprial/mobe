"""What happens to a prepared replacement that somebody else overtakes (#2279).

The dependency is ready and the old worker still runs.  Until the new process
takes over, a stop, a removal, another start or the exit of the old worker
wins: the prepared start then ends without a trace.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.composition.cells.own_member.effects import POLICY_APPLY_FAILED_EVENT
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    _digest,
    _member,
    _rows,
    _set_rules,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    _template_rules,
    real_rig as real_rig,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_restart_keeps_intent import (
    _durable_rows,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.agent_sdk.dependency.replacement.test_application import (
    _destroy,
    _Download,
    _stop,
)
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)

_EXTRA_DENY = "Bash(mobe agent stop:*)"
_BEFORE_THE_OPERATION = "_create_record_before_start"
_BEFORE_THE_HANDOVER = "_run_lifecycle_operation"


class _Gate:
    """Holds the first call of one application method until ``open``."""

    def __init__(self, app: Any, monkeypatch: pytest.MonkeyPatch, method: str) -> None:
        self.reached = threading.Event()
        self._opened = threading.Event()
        self._first = threading.Lock()
        original = getattr(app, method)

        def held(*args: Any, **kwargs: Any) -> Any:
            if self._first.acquire(blocking=False):
                self.reached.set()
                assert self._opened.wait(30.0)
            return original(*args, **kwargs)

        monkeypatch.setattr(app, method, held)

    def open(self) -> None:
        self._opened.set()


class _Prepared:
    """A replacement whose dependency is ready, held shortly before it takes over."""

    def __init__(self, rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self.download = _Download(rig, monkeypatch)
        self.app = self.download.app
        self.launcher = self.download.launcher
        self._monkeypatch = monkeypatch
        self._gates: list[_Gate] = []
        self._caller: threading.Thread | None = None
        self.refusals: list[BaseException] = []

    def gate(self, method: str) -> _Gate:
        gate = _Gate(self.app, self._monkeypatch, method)
        self._gates.append(gate)
        return gate

    def hold(self, method: str) -> None:
        gate = self.gate(method)
        self._caller, self.refusals = self.download.start_in_background()
        self.download.finished.set()
        assert gate.reached.wait(20.0)
        self.download.assert_old_worker_runs()

    def let_go(self) -> None:
        for gate in self._gates:
            gate.open()
        if self._caller is not None:
            self._caller.join(60.0)
            assert not self._caller.is_alive()

    def new_models(self) -> list[str | None]:
        return [spec.model for spec, _, _ in self.launcher.launches[self.download.launched :]]

    def assert_refused(self) -> None:
        [refusal] = self.refusals
        assert getattr(refusal, "code", None) == "HARNESS_START_SUPERSEDED"
        assert "启动期间 agent 被停止或替换" in str(refusal)

    def assert_gone(self) -> None:
        assert not self.download.old.running
        assert _rows(self.app, "foo") == [] and _durable_rows(self.app) == []


@pytest.fixture(name="prepared")
def _prepared(real_rig: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Prepared]:
    prepared = _Prepared(real_rig, monkeypatch)
    yield prepared
    prepared.download.finished.set()
    prepared.let_go()


_either_moment = pytest.mark.parametrize(
    "moment",
    [_BEFORE_THE_OPERATION, _BEFORE_THE_HANDOVER],
    ids=["before-the-operation", "before-the-hand-over"],
)


@_either_moment
def test_an_undisturbed_replacement_takes_over(prepared: _Prepared, moment: str) -> None:
    prepared.hold(moment)
    prepared.let_go()
    assert prepared.refusals == []
    assert prepared.new_models() == ["claude-other-model"]
    assert not prepared.download.old.running and prepared.launcher.launches[-1][2].running
    [stored] = _durable_rows(prepared.app)
    assert (stored.model, stored.status) == ("claude-other-model", "running")
    assert prepared.app.agents.require("foo").model == "claude-other-model"


@_either_moment
def test_a_stopped_agent_stays_stopped(prepared: _Prepared, moment: str) -> None:
    app = prepared.app
    uri = app.agents.require("foo").uri
    prepared.hold(moment)
    _stop(app)
    prepared.assert_gone()
    stopped = app._lifecycle_manager.read_runtime_receipts()[1]
    assert uri in stopped

    prepared.let_go()
    prepared.assert_refused()
    assert prepared.new_models() == []
    prepared.assert_gone()
    assert app._agent_liveness.binding(uri) is None
    assert app._lifecycle_manager.read_runtime_receipts()[1] == stopped


@_either_moment
def test_a_removed_agent_does_not_come_back(prepared: _Prepared, moment: str) -> None:
    app = prepared.app
    uri = app.agents.require("foo").uri
    home = Path(app._agent_registry.home_receipt("foo").path)
    prepared.hold(moment)
    _destroy(app)
    prepared.assert_gone()

    prepared.let_go()
    prepared.assert_refused()
    assert prepared.new_models() == []
    prepared.assert_gone()
    assert app.agents.get("foo") is None and app._agent_registry.get("foo") is None
    assert app._agent_liveness.binding(uri) is None and not home.exists()


@_either_moment
def test_another_start_keeps_its_worker(prepared: _Prepared, moment: str) -> None:
    app = prepared.app
    uri = app.agents.require("foo").uri
    prepared.hold(moment)
    prepared.download.start(model="claude-third")
    assert prepared.new_models() == ["claude-third"]
    binding = app._agent_liveness.binding(uri)

    prepared.let_go()
    prepared.assert_refused()
    assert prepared.new_models() == ["claude-third"]
    assert prepared.launcher.launches[-1][2].running
    [row] = _rows(app, "foo")
    assert row.running
    [stored] = _durable_rows(app)
    assert (stored.model, stored.status) == ("claude-third", "running")
    assert app._agent_liveness.binding(uri) == binding


@_either_moment
def test_a_worker_that_exited_comes_back_with_its_own_settings(
    prepared: _Prepared, moment: str
) -> None:
    app = prepared.app
    [stored] = _durable_rows(app)
    prepared.hold(moment)
    prepared.download.old.running = False
    app._harnesses.reconcile()

    prepared.let_go()
    prepared.assert_refused()
    assert _durable_rows(app) == [stored]

    def back() -> bool:
        app._harnesses.reconcile()
        return any(row.running for row in _rows(app, "foo"))

    wait_until(back, timeout=20.0)
    assert set(prepared.new_models()) == {stored.model}


def _tightened(prepared: _Prepared) -> tuple[Any, str]:
    allow, deny = _template_rules()
    prepared.download.finished.set()
    revised = _set_rules(prepared.app, "foo", allow=allow, deny=[*deny, _EXTRA_DENY])
    return revised, _digest(allow, [*deny, _EXTRA_DENY])


def test_the_stop_of_a_policy_restart_does_not_refuse_its_own_start(prepared: _Prepared) -> None:
    revised, digest = _tightened(prepared)
    wait_until(
        lambda: _member(prepared.app, revised.cell_id).policy_digest == digest, timeout=30.0
    )
    assert _member(prepared.app, revised.cell_id).running
    assert len(prepared.new_models()) == 1 and prepared.launcher.launches[-1][2].running


@pytest.mark.parametrize("end", [_stop, _destroy], ids=["stop", "destroy"])
@pytest.mark.parametrize(
    "moment",
    ["lifecycle_down", "_ipc_lifecycle_start"],
    ids=["before-its-own-stop", "before-its-own-start"],
)
def test_a_policy_restart_does_not_undo_the_users_stop(
    prepared: _Prepared, monkeypatch: pytest.MonkeyPatch, moment: str, end: Callable[[Any], None]
) -> None:
    app = prepared.app
    ended = threading.Event()
    failures: list[dict[str, Any]] = []
    log = app._log

    def seen(level: str, domain: str, event: str, **fields: Any) -> None:
        log(level, domain, event, **fields)
        if event == POLICY_APPLY_FAILED_EVENT:
            failures.append(fields)
            ended.set()

    monkeypatch.setattr(app, "_log", seen)
    gate = prepared.gate(moment)
    _tightened(prepared)
    assert gate.reached.wait(30.0)
    end(app)
    prepared.assert_gone()

    gate.open()
    assert ended.wait(30.0)
    [failure] = failures
    assert failure["code"] == "HARNESS_START_SUPERSEDED" and failure["rolledBack"] is False
    assert prepared.new_models() == []
    prepared.assert_gone()
