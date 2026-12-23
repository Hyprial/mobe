"""The process that a start would replace works on until its SDK is ready (#2279)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.edge.adapters.harness.agent_sdk.interface import (
    AgentSdkDependencyFailed,
    AgentSdkDependencyPending,
)
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.harness.actor.facade import HarnessRuntimeFacade
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.harnesses.agent_sdk.dependency.support import claude, states, wait_for
from tests.daemon.harnesses.agent_sdk.dependency.test_deferred_start import (
    _ensure,
    _lifecycle_actor,
    _remove,
)
from tests.daemon.lifecycle.lifecycle.ports.support import _Process

_KEY = "claude:first"
_OPUS = replace(claude("first"), model="opus")


class _Launcher:
    """Launches at once; ``hold`` makes the next preparations wait for ``release``."""

    def __init__(self) -> None:
        self.started: list[tuple[HarnessLaunchSpec, _Process]] = []
        self.events: list[str] = []
        self.preparing = threading.Event()
        self.prepared = threading.Event()
        self.released = threading.Event()
        self.released.set()
        self.failure: Exception | None = None
        self.obeys_the_limit = True

    def hold(self) -> None:
        self.released.clear()

    def prepare_start(
        self, _spec: HarnessLaunchSpec, wait_seconds: float, _before_download: object
    ) -> bool:
        if self.released.is_set() and self.failure is None:
            return False
        self.preparing.set()
        try:
            if self.failure is not None:
                raise self.failure
            if self.released.wait(wait_seconds if self.obeys_the_limit else 20.0):
                return True
            raise AgentSdkDependencyPending("still downloading", "start it again")
        finally:
            self.prepared.set()

    def start(self, spec: HarnessLaunchSpec) -> _Process:
        process = _Process()
        self.events.append(f"start {spec.model}")
        stop = process.stop

        def stopping() -> None:
            self.events.append(f"stop {spec.model}")
            stop()

        process.stop = stopping
        self.started.append((spec, process))
        return process

    def models(self) -> list[str | None]:
        return [spec.model for spec, _process in self.started]

    def running(self) -> list[str | None]:
        return [spec.model for spec, process in self.started if process.running]


class _Rig:
    """One running Agent whose replacement by another model has to wait."""

    def __init__(self, root: Path) -> None:
        self.now = 0.0
        self.store = DesiredStateStore(root / "desired-state.json")
        self.launcher = _Launcher()
        self.actor, self.events = _lifecycle_actor(self.launcher, self.store, lambda: self.now)
        self.facade = HarnessRuntimeFacade(self.actor)
        self.events.wait(_ensure(self.actor, "start", claude("first")), 20.0)
        self.record = self.actor._records[_KEY]
        self.old = self.launcher.started[0][1]
        self.held = (self.record.spec, self.record.process, self.record.generation)
        self.launcher.hold()

    def replace(self, operation: str = "change", spec: HarnessLaunchSpec = _OPUS) -> str:
        return _ensure(self.actor, operation, spec)

    def replacing(self) -> str:
        correlation = self.replace()
        assert self.launcher.preparing.wait(20.0)
        return correlation

    def finish_late(self) -> None:
        """Let the preparation end now and give every later start its chance."""

        self.launcher.released.set()
        assert self.launcher.prepared.wait(20.0)
        self.settle()

    def settle(self) -> None:
        for _ in range(20):
            self.now += 10.0
            self.facade.reconcile()
            time.sleep(0.01)

    def assert_untouched(self) -> None:
        record = self.actor._records[_KEY]
        assert record is self.record
        assert (record.spec, record.process, record.generation) == self.held
        assert not record.starting and not record.start_deferred
        assert self.old.running and self.old.stop_calls == 0
        assert self.launcher.running() == [None]
        [row] = self.facade.status()
        assert row["running"] and not (row.get("state") or row.get("error"))
        [stored] = self.store.load().harnesses
        assert (stored.status, stored.model) == ("running", None)
        assert self.facade.drain_failed_events() == ()


@pytest.fixture(name="rig")
def _rig(tmp_path: Path) -> Iterator[_Rig]:
    rig = _Rig(tmp_path)
    yield rig
    rig.launcher.released.set()
    assert rig.actor.close_runtime(5.0)


def test_a_start_that_finally_failed_is_answered_without_another_attempt(rig: _Rig) -> None:
    rig.launcher.failure = AgentSdkDependencyFailed("the disk is full")
    asked: list[str] = []
    prepare = rig.launcher.prepare_start

    def counted(spec: HarnessLaunchSpec, wait_seconds: float, before_download: object) -> bool:
        asked.append(spec.name)
        return prepare(spec, wait_seconds, before_download)

    rig.launcher.prepare_start = counted
    failure = rig.events.wait_failed(_ensure(rig.actor, "first start", claude("second")), 20.0)
    assert "the disk is full" in failure.detail
    rig.settle()
    assert asked == ["second"]


def test_the_old_process_works_on_while_the_dependency_is_prepared(rig: _Rig) -> None:
    rig.replacing()
    rig.settle()
    rig.assert_untouched()


@pytest.mark.parametrize(
    ("failure", "reason"),
    [(None, "start it again"), (RuntimeError("no space left on the disk"), "no space left")],
    ids=["deferred", "failed"],
)
def test_a_replacement_that_cannot_be_prepared_changes_nothing(
    rig: _Rig, failure: Exception | None, reason: str
) -> None:
    rig.launcher.failure = failure
    answer = rig.events.wait_failed(rig.replace(), 20.0)
    assert answer.code == "HARNESS_START_FAILED" and reason in answer.detail
    rig.assert_untouched()

    rig.launcher.failure = None
    rig.launcher.released.set()
    rig.settle()
    rig.assert_untouched()
    assert rig.launcher.models() == [None]

    rig.events.wait(rig.replace("by hand"), 20.0)
    assert rig.launcher.running() == ["opus"]
    rig.events.wait(_remove(rig.actor, "stop", "first"), 20.0)
    assert rig.launcher.running() == []


def test_a_stop_after_a_deferred_replacement_ends_the_old_process(rig: _Rig) -> None:
    rig.events.wait_failed(rig.replace(), 20.0)
    rig.assert_untouched()
    rig.events.wait(_remove(rig.actor, "stop", "first"), 20.0)
    assert rig.old.stop_calls == 1 and not rig.old.running
    assert rig.facade.status() == () and states(rig.store) == {}


def test_a_start_outside_a_lifecycle_operation_also_waits_first(rig: _Rig) -> None:
    with pytest.raises(RuntimeError, match="start it again"):
        rig.facade.start(_OPUS)
    rig.assert_untouched()
    rig.launcher.released.set()
    assert rig.facade.start(_OPUS)
    assert rig.launcher.events == ["start None", "stop None", "start opus"]


def test_a_ready_dependency_stops_once_and_starts_once(rig: _Rig) -> None:
    correlation = rig.replacing()
    rig.assert_untouched()
    rig.launcher.released.set()
    rig.events.wait(correlation, 20.0)
    rig.settle()
    assert rig.launcher.events == ["start None", "stop None", "start opus"]
    [stored] = rig.store.load().harnesses
    assert (stored.status, stored.model) == ("running", "opus")
    [row] = rig.facade.status()
    assert row["running"] and not (row.get("state") or row.get("error"))


def test_a_stop_during_the_wait_ends_the_old_process_and_the_replacement(rig: _Rig) -> None:
    correlation = rig.replacing()
    rig.assert_untouched()
    rig.events.wait(_remove(rig.actor, "stop", "first"), 20.0)
    assert rig.events.wait_failed(correlation, 20.0).code == "HARNESS_START_SUPERSEDED"
    assert rig.launcher.running() == []
    rig.finish_late()
    assert rig.launcher.models() == [None]
    assert rig.facade.status() == () and states(rig.store) == {}


def test_the_end_of_the_runtime_during_the_wait_ends_the_old_process(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    correlation = rig.replacing()
    rig.assert_untouched()
    rig.launcher.obeys_the_limit = False
    closing = threading.Thread(target=rig.facade.stop, args=(5.0,))
    closing.start()
    assert rig.events.wait_failed(correlation, 20.0).code == "HARNESS_RUNTIME_CLOSING"
    rig.launcher.released.set()
    closing.join(20.0)
    assert not closing.is_alive()
    assert rig.launcher.events == ["start None", "stop None"]
    assert states(rig.store) == {"first": "running"}


@pytest.mark.parametrize("model", [None, "sonnet"], ids=["old-config", "third-config"])
def test_another_start_during_the_wait_takes_the_place_of_the_first(
    rig: _Rig, model: str | None
) -> None:
    correlation = rig.replacing()
    rig.assert_untouched()
    latest = rig.replace("latest", replace(claude("first"), model=model))
    assert rig.events.wait_failed(correlation, 20.0).code == "HARNESS_START_SUPERSEDED"
    rig.launcher.released.set()
    rig.events.wait(latest, 20.0)
    rig.finish_late()
    assert rig.launcher.models() == ([None] if model is None else [None, "sonnet"])
    assert rig.launcher.running() == [model]
    assert [spec.model for spec in rig.store.load().harnesses] == [model]


def test_an_old_process_that_exits_during_the_wait_is_not_replaced(rig: _Rig) -> None:
    correlation = rig.replacing()
    rig.assert_untouched()
    rig.old.running = False
    rig.facade.reconcile()
    answer = rig.events.wait_failed(correlation, 20.0)
    assert "exited while its replacement was being prepared" in answer.detail
    rig.finish_late()
    assert "opus" not in rig.launcher.models()
    assert [spec.model for spec in rig.store.load().harnesses] == [None]


def test_an_exit_seen_only_when_the_dependency_is_ready_is_not_replaced(rig: _Rig) -> None:
    correlation = rig.replacing()
    rig.old.running = False
    rig.record.process.refresh()
    wait_for(lambda: not rig.record.process.running, "the exit of the old process")
    rig.launcher.released.set()
    answer = rig.events.wait_failed(correlation, 20.0)
    assert "exited while its replacement was being prepared" in answer.detail
    rig.settle()
    assert "opus" not in rig.launcher.models()


def _never_prepared(rig: _Rig) -> str:
    rig.launcher.obeys_the_limit = False
    rig.replacing()
    return "HARNESS_START_TIMEOUT"


def _no_admission(rig: _Rig) -> str:
    rig.actor._start_admission_width = 0
    rig.replace()
    return "PORT_OVERLOADED"


@pytest.mark.parametrize("obstacle", [_never_prepared, _no_admission])
def test_a_replacement_that_gets_no_turn_changes_nothing(
    rig: _Rig, obstacle: Callable[[_Rig], str]
) -> None:
    code = obstacle(rig)
    assert rig.events.wait_failed("lifecycle:change:forward:0", 20.0).code == code
    rig.assert_untouched()
    rig.launcher.released.set()
    rig.settle()
    rig.assert_untouched()
    assert rig.launcher.models() == [None]
