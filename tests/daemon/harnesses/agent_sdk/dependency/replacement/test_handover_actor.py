"""The credential of a prepared replacement, as the harness runtime checks it (#2279)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.runtime.ports import LifecycleMutationFailed
from mobe.core.runtime.harness.runtime.ports import (
    REPLACEMENT_OVERTAKEN,
    REPLACEMENT_OVERTAKEN_CODE,
    EnsureHarnessCommand,
    HarnessLaunchProjection,
    HarnessReplacementPrepared,
    PrepareHarnessReplacementCommand,
    RemoveHarnessCommand,
)
from mobe.kernel import HarnessLaunchSpec, PortCommandRejected
from tests.daemon.harnesses.agent_sdk.dependency.replacement.test_running_process import (
    _KEY,
    _OPUS,
    _Rig,
)
from tests.daemon.harnesses.agent_sdk.dependency.support import claude, states, wait_for
from tests.daemon.harnesses.agent_sdk.dependency.test_deferred_start import _remove
from tests.daemon.lifecycle.lifecycle.ports.support import _request

_SONNET = replace(claude("first"), model="sonnet")


def _projection(spec: HarnessLaunchSpec) -> HarnessLaunchProjection:
    return HarnessLaunchProjection(
        spec.harness, spec.name, spec.headless, cwd=spec.cwd, model=spec.model
    )


class _Prepared(_Rig):
    """A running Agent whose replacement is prepared by one command and done by another."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.launcher.released.set()
        self._asked = 0

    def prepare(self, spec: HarnessLaunchSpec = _OPUS, *, restart: bool = False) -> str | None:
        self._asked += 1
        correlation = f"prepare-{self._asked}"
        self.actor.submit(
            PrepareHarnessReplacementCommand(correlation, _projection(spec), restart)
        )
        answer = self.events.wait_event(HarnessReplacementPrepared, correlation, 20.0)
        assert isinstance(answer, HarnessReplacementPrepared) and answer.harness_id == _KEY
        return answer.replaces

    def start(self, operation: str, replaces: str | None, spec: HarnessLaunchSpec = _OPUS) -> str:
        request = _request(operation, 0, None)
        command = EnsureHarnessCommand(
            request.correlation_id, _projection(spec), replaces=replaces
        )
        self.actor.submit(_request(operation, 0, command))
        return request.correlation_id

    def stop(self, operation: str, replaces: str | None) -> str:
        request = _request(operation, 0, None)
        command = RemoveHarnessCommand(
            request.correlation_id, "claude", "first", replaces=replaces
        )
        self.actor.submit(_request(operation, 0, command))
        return request.correlation_id

    def refusal(self, correlation: str) -> PortCommandRejected | LifecycleMutationFailed:
        """The answer to a command that failed, before or after it was recorded."""

        return self.events._wait_for(
            (PortCommandRejected, LifecycleMutationFailed), correlation, 20.0, "refusal"
        )

    def assert_refused(self, correlation: str) -> None:
        answer = self.refusal(correlation)
        assert (answer.code, answer.detail) == (REPLACEMENT_OVERTAKEN_CODE, REPLACEMENT_OVERTAKEN)

    def exit(self) -> None:
        owner = self.record.process
        self.old.running = False
        owner.refresh()
        wait_for(lambda: not owner.running, "the exit of the old process")


@pytest.fixture(name="rig")
def _rig(tmp_path: Path) -> Iterator[_Prepared]:
    rig = _Prepared(tmp_path)
    yield rig
    assert rig.actor.close_runtime(5.0)


def test_a_prepared_replacement_gets_a_credential_and_takes_over(rig: _Prepared) -> None:
    token = rig.prepare()
    assert token
    rig.assert_untouched()
    rig.events.wait(rig.start("change", token), 20.0)
    assert rig.launcher.events == ["start None", "stop None", "start opus"]


def test_what_replaces_nothing_gets_no_credential(rig: _Prepared) -> None:
    assert rig.prepare(claude("first")) is None
    assert rig.prepare(claude("first"), restart=True)
    rig.events.wait(_remove(rig.actor, "stop", "first"), 20.0)
    assert rig.prepare() is None
    rig.events.wait(rig.start("again", None), 20.0)
    assert rig.launcher.running() == ["opus"]


def test_nothing_returns_after_a_stop(rig: _Prepared) -> None:
    token = rig.prepare()
    rig.events.wait(_remove(rig.actor, "stop", "first"), 20.0)
    rig.assert_refused(rig.start("change", token))
    rig.settle()
    assert rig.launcher.models() == [None] and rig.launcher.running() == []
    assert rig.facade.status() == () and states(rig.store) == {}


@pytest.mark.parametrize("latest", ["the same settings", "other settings"])
def test_only_the_latest_preparation_counts(rig: _Prepared, latest: str) -> None:
    first = rig.prepare()
    second = rig.prepare(_OPUS if latest == "the same settings" else _SONNET)
    assert first != second
    rig.assert_refused(rig.start("first", first))
    rig.assert_untouched()
    rig.events.wait(rig.start("second", second), 20.0)
    assert rig.launcher.running() == ["opus"]


def test_a_finished_start_of_somebody_else_is_kept(rig: _Prepared) -> None:
    token = rig.prepare()
    rig.events.wait(rig.start("other", None, _SONNET), 20.0)
    rig.assert_refused(rig.start("change", token))
    rig.assert_refused(rig.stop("own stop", token))
    rig.settle()
    assert rig.launcher.running() == ["sonnet"]
    assert [spec.model for spec in rig.store.load().harnesses] == ["sonnet"]


@pytest.mark.parametrize("reconciled", [False, True], ids=["just-now", "reconciled"])
def test_an_exited_process_comes_back_as_it_was(rig: _Prepared, reconciled: bool) -> None:
    token = rig.prepare()
    rig.exit()
    if reconciled:
        rig.facade.reconcile()
    rig.assert_refused(rig.start("change", token))
    assert rig.actor._records[_KEY] is rig.record
    rig.settle()
    assert rig.launcher.running() == [None]
    assert rig.launcher.models() == [None, None]
    assert [spec.model for spec in rig.store.load().harnesses] == [None]


def test_an_exit_while_the_change_is_recorded_is_an_exit(
    rig: _Prepared, monkeypatch: pytest.MonkeyPatch
) -> None:
    apply = rig.store.apply_harness_lifecycle

    def exits_meanwhile(*args: object, **options: object) -> object:
        applied = apply(*args, **options)
        rig.exit()
        return applied

    monkeypatch.setattr(rig.store, "apply_harness_lifecycle", exits_meanwhile)
    rig.assert_refused(rig.start("change", rig.prepare()))
    rig.settle()
    assert rig.launcher.running() == [None]
    assert rig.launcher.models() == [None, None]
    assert [spec.model for spec in rig.store.load().harnesses] == [None]


def test_the_holder_may_stop_the_old_process_itself(rig: _Prepared) -> None:
    token = rig.prepare()
    rig.events.wait(rig.stop("own stop", token), 20.0)
    assert rig.launcher.running() == []
    rig.events.wait(rig.start("own start", token), 20.0)
    assert rig.launcher.events == ["start None", "stop None", "start opus"]


def test_a_stop_by_the_user_wins_between_the_two_steps_of_the_holder(rig: _Prepared) -> None:
    token = rig.prepare()
    rig.events.wait(rig.stop("own stop", token), 20.0)
    rig.events.wait(_remove(rig.actor, "stop", "first"), 20.0)
    rig.assert_refused(rig.start("own start", token))
    assert rig.launcher.models() == [None] and states(rig.store) == {}


def test_a_repeated_launch_of_the_same_start_is_not_refused(rig: _Prepared) -> None:
    launch, failures = rig.launcher.start, [RuntimeError("did not come up")]

    def start(spec: HarnessLaunchSpec):
        if failures:
            raise failures.pop()
        return launch(spec)

    rig.launcher.start = start
    rig.events.wait(rig.start("change", rig.prepare()), 20.0)
    assert failures == [] and rig.launcher.running() == ["opus"]


def test_nothing_is_started_while_the_runtime_ends(rig: _Prepared) -> None:
    token = rig.prepare()
    rig.facade.stop(5.0)
    rig.refusal(rig.start("change", token))
    assert rig.launcher.events == ["start None", "stop None"]
    assert [spec.model for spec in rig.store.load().harnesses] == [None]


def test_a_restart_is_not_prepared_while_another_start_is_under_way(rig: _Prepared) -> None:
    """Its holder would stop and start beside that start; an ordinary start only gets no credential."""

    launch, reached, go_on = rig.launcher.start, threading.Event(), threading.Event()

    def held(spec: HarnessLaunchSpec):
        reached.set()
        assert go_on.wait(20.0)
        return launch(spec)

    rig.launcher.start = held
    other = rig.start("other", None, _SONNET)
    try:
        assert reached.wait(20.0)
        rig.actor.submit(PrepareHarnessReplacementCommand("restart", _projection(_OPUS), True))
        rig.assert_refused("restart")
        assert rig.prepare() is None
    finally:
        go_on.set()
    rig.events.wait(other, 20.0)
    assert rig.launcher.running() == ["sonnet"]
