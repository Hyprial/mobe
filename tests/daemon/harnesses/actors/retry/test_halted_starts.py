"""Once the daemon begins to stop, no Agent process is started any more (#2580).

A start that the stop cuts short says nothing about the Agent: its saved row
stays ``running``, so the next daemon restores it.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand
from mobe.core.runtime.ports import LifecycleMutationFailed
from mobe.kernel import HarnessLaunchProjection, LifecycleMutationRequest, ipc_errors
from tests.daemon.application.restore.test_daemon_restore_settlement import (
    _StubDesiredState,
)
from tests.daemon.harnesses.actors.replacement.test_failed_replacement import (
    _close_test_applications as _close_test_applications,
    real_rig as real_rig,
    rig as rig,
)
from tests.daemon.harnesses.actors.test_registered_restore import (
    _eventually,
    _Launcher,
    _spec,
    fleet as fleet,
)

_ROWS = {("pi", name, None): "running" for name in "abcde"}


def _statuses(state: _StubDesiredState) -> set[str]:
    return {row.status for row in state.load().harnesses}


def _tick(held, times: int = 5) -> None:
    for _ in range(times):
        held.facade.reconcile()


def test_restore_targets_without_a_process_are_handed_back(fleet) -> None:
    state = _StubDesiredState(set(), _ROWS)
    launcher = _Launcher("a", "b", "c", "d")
    held = fleet(launcher, desired_state=state, failure_budget=1)
    held.register("a", "b", "c", "d", "e")
    held.release("a", "b", "c", "d", "e")
    _eventually(lambda: sum(launcher.calls.values()) == 4, "four starts")
    launcher.broken.update("abcd")

    assert held.runtime.halt_starts()
    for gate in launcher.gates.values():
        gate.set()

    assert held.summary() == (5, 0, 0, 5)
    _tick(held)
    assert launcher.calls == {"a": 1, "b": 1, "c": 1, "d": 1}
    assert _statuses(state) == {"running"}
    assert held.facade.drain_failure_notices() == ()


def test_a_held_restore_target_is_handed_back(fleet) -> None:
    state = _StubDesiredState(set(), _ROWS)
    held = fleet(_Launcher(), desired_state=state)
    held.register("a")

    assert held.runtime.halt_starts()

    assert held.summary() == (1, 0, 0, 1)
    assert not held.facade.decide_restore("restore-after-boot", "pi:a", _spec("a"))
    assert not held.launcher.calls
    assert _statuses(state) == {"running"}


def test_an_automatic_restart_that_fails_while_stopping_is_not_a_failure(fleet) -> None:
    state = _StubDesiredState(set(), _ROWS)
    launcher = _Launcher("a")
    launcher.gates["a"].set()
    held = fleet(launcher, desired_state=state, failure_budget=2)
    assert held.facade.start(_spec("a"))
    launcher.gates["a"].clear()
    launcher.processes["a"][0].running = False
    _eventually(lambda: held.facade.reconcile() is not None and launcher.calls["a"] == 2, "restart")
    launcher.broken.add("a")

    assert held.runtime.halt_starts()
    launcher.gates["a"].set()
    actor = held.facade._actor
    _eventually(lambda: not actor._start_threads, "the restart's end")
    _tick(held)

    assert launcher.calls["a"] == 2
    assert _statuses(state) == {"running"}
    assert held.facade.drain_failure_notices() == ()


def test_a_crash_while_stopping_starts_nothing_and_is_not_a_failure(fleet) -> None:
    state = _StubDesiredState(set(), _ROWS)
    held = fleet(_Launcher(), desired_state=state, failure_budget=1)
    assert held.facade.start(_spec("a"))

    assert held.runtime.halt_starts()
    held.launcher.processes["a"][0].running = False
    _tick(held)

    assert held.launcher.calls == {"a": 1}
    assert _statuses(state) == {"running"}


def test_a_new_start_is_refused_at_once(fleet) -> None:
    held = fleet(_Launcher())
    assert held.runtime.halt_starts()

    with pytest.raises(RuntimeError) as refused:
        held.facade.start(_spec("a"))

    assert refused.value.code == ipc_errors.HARNESS_RUNTIME_CLOSING
    assert not held.launcher.calls


def test_a_replacement_refused_while_stopping_keeps_the_running_process(fleet) -> None:
    held = fleet(_Launcher())
    assert held.facade.start(_spec("a"))
    running = held.facade._actor._records["pi:a"].spec
    assert held.runtime.halt_starts()

    with pytest.raises(RuntimeError) as refused:
        held.facade.start(replace(_spec("a"), model="other"))

    assert refused.value.code == ipc_errors.HARNESS_RUNTIME_CLOSING
    assert held.facade._actor._records["pi:a"].spec == running
    assert held.running("a") and held.launcher.live("a") == 1
    held.stop(10.0)
    assert (held.launcher.calls["a"], held.launcher.live("a")) == (1, 0)


def test_a_restart_that_succeeds_while_stopping_is_stopped_with_the_rest(fleet) -> None:
    launcher = _Launcher("a")
    launcher.gates["a"].set()
    held = fleet(launcher, failure_budget=2)
    assert held.facade.start(_spec("a"))
    launcher.gates["a"].clear()
    launcher.processes["a"][0].running = False
    _eventually(lambda: held.facade.reconcile() is not None and launcher.calls["a"] == 2, "restart")

    assert held.runtime.halt_starts()
    launcher.gates["a"].set()
    _eventually(lambda: launcher.live("a") == 1, "the restarted process")
    held.stop(10.0)

    assert held.runtime.drain_complete
    assert (launcher.calls["a"], launcher.live("a")) == (2, 0)


def test_a_refused_start_is_answered_again_when_it_is_sent_again(rig) -> None:
    rig.begin(managed=True)
    rig.settled()
    answers: list[object] = []
    rig.harness._event_sinks.append(answers.append)
    assert rig.harness.halt_starts()
    request = LifecycleMutationRequest(
        "again", "attempt", "operation", None,
        EnsureHarnessCommand("again:ensure", HarnessLaunchProjection("pi", "other", True)),
    )

    def failures() -> list[LifecycleMutationFailed]:
        return [item for item in answers if isinstance(item, LifecycleMutationFailed)]

    asked = ["again", "again", "another-correlation"]
    for count, correlation_id in enumerate(asked, start=1):
        rig.harness._admit(replace(request, correlation_id=correlation_id))
        _eventually(lambda: len(failures()) == count, f"answer {count}")

    assert [item.correlation_id for item in failures()] == asked
    assert {item.code for item in failures()} == {ipc_errors.HARNESS_RUNTIME_CLOSING}


@pytest.mark.parametrize("told", [False, True], ids=["before-the-command", "after-the-command"])
def test_a_start_refused_while_it_is_being_saved_leaves_the_saved_agent(rig, monkeypatch, told) -> None:
    rig.begin(managed=True)
    rig.settled()
    state, actor = rig.app.desired_state, rig.harness
    rows, apply = state.load().harnesses, state.apply_harness_lifecycle

    def apply_after_the_halt(*args, **kwargs):
        if told:
            assert actor.halt_starts()
            _eventually(
                lambda: any(entry[1] for entry in tuple(actor._starts_being_applied.values())), "the end"
            )
        else:
            actor._starts_halted = True
        return apply(*args, **kwargs)

    monkeypatch.setattr(state, "apply_harness_lifecycle", apply_after_the_halt)
    rig.refuse(rig.new, "stopping|stopped before it finished")
    monkeypatch.setattr(state, "apply_harness_lifecycle", apply)

    rig.owns_old()
    assert state.load().harnesses == rows
    assert not state.load().lifecycle_receipts or all(
        receipt.completed for receipt in state.load().lifecycle_receipts
    )
    assert not rig.client.drain_failed_events()
