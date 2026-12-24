"""Required behaviour of leftover cleanup, stated against a fake mechanism."""

import pytest

from mobe.core.app.terminals.leftovers import (
    LaunchIdentity,
    LeftoverChecks,
    LeftoverProcess,
    LeftoverState,
    clear_leftovers,
)

from .fake import LAUNCH, LEADER, FakeProcesses


def test_dead_leader_with_a_live_child_is_ended_and_confirmed() -> None:
    table = FakeProcesses()
    child = table.add(101)

    result = clear_leftovers(LEADER, table, timeout=5)

    assert (result.state, result.processes) == (LeftoverState.ENDED, (child,))
    assert table.rows == {}
    assert table.finds == 2


def test_stranger_on_a_reused_pid_is_left_alone() -> None:
    table = FakeProcesses()
    table.add(100, launch=None, marker="born-later")

    result = clear_leftovers(LEADER, table, timeout=5)

    assert result.state is LeftoverState.CLEAR
    assert table.signalled == []
    assert 100 in table.rows


def test_pid_reused_between_find_and_end_is_not_signalled() -> None:
    class Reusing(FakeProcesses):
        def end(self, processes, *, timeout):
            self.add(101, launch=None, marker="born-later")
            super().end(processes, timeout=timeout)

    table = Reusing()
    table.add(101)

    result = clear_leftovers(LEADER, table, timeout=5)

    assert result.state is LeftoverState.ENDED
    assert table.signalled == []
    assert table.rows[101].marker == "born-later"


def test_child_in_its_own_process_group_is_ended() -> None:
    table = FakeProcesses()
    table.add(101, group=101)

    result = clear_leftovers(LEADER, table, timeout=5)

    assert result.state is LeftoverState.ENDED
    assert table.rows == {}


def test_nothing_left_signals_nothing() -> None:
    table = FakeProcesses()

    assert clear_leftovers(LEADER, table, timeout=5).state is LeftoverState.CLEAR
    assert table.signalled == []


def test_survivor_is_reported_alive() -> None:
    table = FakeProcesses()
    child = table.add(101, stubborn=True)

    result = clear_leftovers(LEADER, table, timeout=5)

    assert (result.state, result.processes) == (LeftoverState.ALIVE, (child,))


def test_failed_end_is_reported_with_its_reason() -> None:
    table = FakeProcesses()
    table.add(101)
    table.end_error = PermissionError("not permitted")

    result = clear_leftovers(LEADER, table, timeout=5)

    assert result.state is LeftoverState.ALIVE
    assert result.detail == "not permitted"


def test_unprovable_leftovers_are_unknown_and_untouched() -> None:
    table = FakeProcesses()
    table.add(101)
    table.unknown = True

    assert clear_leftovers(LEADER, table, timeout=5).state is LeftoverState.UNKNOWN
    assert table.signalled == []


@pytest.mark.parametrize("identity", [
    LaunchIdentity(None, 100, "born-100"),
    LaunchIdentity(LAUNCH, None, "born-100"),
    LaunchIdentity(LAUNCH, 100, None),
    LaunchIdentity(LAUNCH, 0, "born-100"),
])
def test_incomplete_identity_never_reaches_the_mechanism(identity) -> None:
    table = FakeProcesses()
    table.add(100)

    assert clear_leftovers(identity, table, timeout=5).state is LeftoverState.UNKNOWN
    assert table.finds == 0
    assert table.signalled == []


def test_a_bare_pid_cannot_be_named_as_a_leftover() -> None:
    with pytest.raises(ValueError):
        LeftoverProcess(101, "")


def test_relaunch_waits_until_the_check_has_finished() -> None:
    during = []

    class Observing(FakeProcesses):
        def end(self, processes, *, timeout):
            during.append(checks.finished_result(LAUNCH))
            super().end(processes, timeout=timeout)

    table = Observing()
    table.add(101)
    checks = LeftoverChecks(table)
    assert checks.finished_result(LAUNCH) is None

    result = checks.run(LEADER, timeout=5)

    assert during == [None]
    assert checks.finished_result(LAUNCH) == result


def test_a_check_that_crashed_keeps_the_relaunch_blocked() -> None:
    class Crashing(FakeProcesses):
        def find(self, identity, *, timeout):
            raise RuntimeError("unexpected")

    checks = LeftoverChecks(Crashing())

    with pytest.raises(RuntimeError):
        checks.run(LEADER, timeout=5)

    assert checks.finished_result(LAUNCH) is None
