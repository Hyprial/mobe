"""Policy of leftover cleanup, stated against a scripted mechanism."""

import time

import pytest

from mobe.core.app.terminals.leftovers import (
    LaunchIdentity,
    LeftoverMechanismUndecided,
    LeftoverProcess,
    LeftoverState,
    UndecidedMechanism,
    clear_leftovers,
)

from .fake import LAUNCH, LEADER, FakeProcesses

CHILD = LeftoverProcess(101, "born-101")


def test_leftovers_are_ended_and_confirmed() -> None:
    table = FakeProcesses(101)

    result = clear_leftovers(LEADER, table, timeout=5)

    assert (result.state, result.processes) == (LeftoverState.ENDED, (CHILD,))
    assert len(table.finds) == 2


def test_nothing_left_signals_nothing() -> None:
    table = FakeProcesses()

    assert clear_leftovers(LEADER, table, timeout=5).state is LeftoverState.CLEAR
    assert table.ends == []


def test_survivor_is_reported_alive() -> None:
    table = FakeProcesses(101)
    table.stubborn = True

    result = clear_leftovers(LEADER, table, timeout=5)

    assert (result.state, result.processes) == (LeftoverState.ALIVE, (CHILD,))


def test_failed_end_is_reported_with_its_reason() -> None:
    table = FakeProcesses(101)
    table.stubborn = True
    table.end_error = PermissionError("not permitted")

    result = clear_leftovers(LEADER, table, timeout=5)

    assert (result.state, result.detail) == (LeftoverState.ALIVE, "not permitted")


def test_error_without_a_message_is_reported_by_its_type() -> None:
    table = FakeProcesses(101)
    table.stubborn = True
    table.end_error = PermissionError()

    assert clear_leftovers(LEADER, table, timeout=5).detail == "PermissionError"


def test_processes_that_exit_although_end_failed_are_ended() -> None:
    table = FakeProcesses(101)
    table.end_error = PermissionError("not permitted")

    assert clear_leftovers(LEADER, table, timeout=5).state is LeftoverState.ENDED


def test_unprovable_leftovers_are_unknown_and_untouched() -> None:
    table = FakeProcesses(101)
    table.unknown = True

    assert clear_leftovers(LEADER, table, timeout=5).state is LeftoverState.UNKNOWN
    assert table.ends == []


def test_failed_first_look_is_unknown() -> None:
    class Failing(FakeProcesses):
        def find(self, identity, *, timeout):
            raise TimeoutError()

    table = Failing(101)

    result = clear_leftovers(LEADER, table, timeout=5)

    assert (result.state, result.detail) == (LeftoverState.UNKNOWN, "TimeoutError")
    assert table.ends == []


@pytest.mark.parametrize("second, reason", [
    (OSError("look failed"), "look failed"),
    (None, "end could not be confirmed"),
])
@pytest.mark.parametrize("end_error", [None, PermissionError("not permitted")])
def test_failed_second_look_is_unknown_and_keeps_every_reason(second, reason, end_error) -> None:
    class Blind(FakeProcesses):
        def find(self, identity, *, timeout):
            if not self.ends:
                return super().find(identity, timeout=timeout)
            if second is None:
                return None
            raise second

    table = Blind(101)
    table.end_error = end_error

    result = clear_leftovers(LEADER, table, timeout=5)

    assert (result.state, result.processes) == (LeftoverState.UNKNOWN, (CHILD,))
    assert result.detail == (reason if end_error is None else f"not permitted; {reason}")


@pytest.mark.parametrize("shape", [list, iter])
def test_what_a_look_returns_is_kept_as_a_tuple(shape) -> None:
    class Shaped(FakeProcesses):
        def find(self, identity, *, timeout):
            return shape(super().find(identity, timeout=timeout))

    result = clear_leftovers(LEADER, Shaped(101), timeout=5)

    assert (result.state, result.processes) == (LeftoverState.ENDED, (CHILD,))


def test_a_look_that_returns_bare_pids_is_refused_before_any_end() -> None:
    class Bare(FakeProcesses):
        def find(self, identity, *, timeout):
            return (101,)

    table = Bare()

    with pytest.raises(TypeError):
        clear_leftovers(LEADER, table, timeout=5)
    assert table.ends == []


@pytest.mark.parametrize("timeout", [0, -1, float("nan")])
def test_without_time_the_mechanism_is_not_called(timeout) -> None:
    table = FakeProcesses(101)

    assert clear_leftovers(LEADER, table, timeout=timeout).state is LeftoverState.UNKNOWN
    assert table.finds == table.ends == []


def test_the_three_calls_share_one_time_limit() -> None:
    class Slow(FakeProcesses):
        def end(self, processes, *, timeout):
            super().end(processes, timeout=timeout)
            time.sleep(0.3)

    table = Slow(101)

    clear_leftovers(LEADER, table, timeout=0.2)

    assert 0 < table.ends[0] <= table.finds[0] <= 0.2 + 1e-6
    assert table.finds[1] == 0.0


@pytest.mark.parametrize("identity", [
    LaunchIdentity(None, 100, "born-100"),
    LaunchIdentity("", 100, "born-100"),
    LaunchIdentity("   ", 100, "born-100"),
    LaunchIdentity(123, 100, "born-100"),
    LaunchIdentity(LAUNCH, None, "born-100"),
    LaunchIdentity(LAUNCH, 0, "born-100"),
    LaunchIdentity(LAUNCH, -1, "born-100"),
    LaunchIdentity(LAUNCH, True, "born-100"),
    LaunchIdentity(LAUNCH, 100, None),
    LaunchIdentity(LAUNCH, 100, "   "),
    LaunchIdentity(LAUNCH, 100, True),
])
def test_incomplete_identity_never_reaches_the_mechanism(identity) -> None:
    table = FakeProcesses(101)

    assert clear_leftovers(identity, table, timeout=5).state is LeftoverState.UNKNOWN
    assert table.finds == table.ends == []


@pytest.mark.parametrize("pid, marker", [
    (101, ""), (101, "   "), (101, None), (101, 7), (0, "born"), (-1, "born"), (True, "born"),
])
def test_a_bare_pid_cannot_be_named_as_a_leftover(pid, marker) -> None:
    with pytest.raises(ValueError):
        LeftoverProcess(pid, marker)


def test_the_placeholder_mechanism_refuses_both_calls() -> None:
    mechanism = UndecidedMechanism()

    with pytest.raises(LeftoverMechanismUndecided):
        mechanism.find(LEADER, timeout=1)
    with pytest.raises(LeftoverMechanismUndecided):
        mechanism.end((CHILD,), timeout=1)
