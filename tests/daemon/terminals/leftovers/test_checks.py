# The two-thread cases hold the first check inside end() until the second
# caller is queued. Every wait has a limit, so a wrong implementation fails
# and does not hang.
"""The relaunch gate, alone and with two callers for one launch."""

import threading
import time

import pytest

from mobe.core.app.terminals.leftovers import LaunchIdentity, LeftoverChecks, LeftoverState

from .fake import LAUNCH, LEADER, FakeProcesses

LIMIT = 10


class Held(FakeProcesses):
    """Holds the first end() until released; ``second`` acts on the next look."""

    def __init__(self) -> None:
        super().__init__(101)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.second = None
        self.during_second = []
        self.checks = LeftoverChecks(self)

    def find(self, identity, *, timeout):
        if self.ends and len(self.finds) == 2:
            self.during_second.append(self.checks.finished_result(LAUNCH))
            if self.second is not None:
                self.second(self)
        return super().find(identity, timeout=timeout)

    def end(self, processes, *, timeout):
        if not self.entered.is_set():
            self.entered.set()
            assert self.release.wait(LIMIT)
        super().end(processes, timeout=timeout)


def _call(checks, outcomes, name, timeout=LIMIT):
    def target():
        try:
            outcomes[name] = checks.run(LEADER, timeout=timeout)
        except RuntimeError as error:
            outcomes[name] = error

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread


def _both(table):
    outcomes = {}
    first = _call(table.checks, outcomes, "first")
    assert table.entered.wait(LIMIT)
    second = _call(table.checks, outcomes, "second")
    deadline = time.monotonic() + LIMIT
    while table.checks._callers.get(LAUNCH) != 2:
        assert time.monotonic() < deadline
        time.sleep(0.001)
    assert len(table.finds) == 1
    table.release.set()
    first.join(LIMIT)
    second.join(LIMIT)
    return outcomes


def test_a_second_check_runs_after_the_first_and_its_result_stands() -> None:
    table = Held()

    def appear(fake):
        fake.alive = list(FakeProcesses(102).alive)
        fake.stubborn = True

    table.second = appear

    outcomes = _both(table)

    assert outcomes["first"].state is LeftoverState.ENDED
    assert outcomes["second"].state is LeftoverState.ALIVE
    assert table.during_second == [None]
    assert table.checks.finished_result(LAUNCH) == outcomes["second"]


def test_a_second_check_that_crashes_leaves_no_result() -> None:
    table = Held()

    def crash(fake):
        raise RuntimeError("unexpected")

    table.second = crash

    outcomes = _both(table)

    assert outcomes["first"].state is LeftoverState.ENDED
    assert isinstance(outcomes["second"], RuntimeError)
    assert table.checks.finished_result(LAUNCH) is None


def test_a_caller_that_cannot_get_its_turn_gets_unknown() -> None:
    table = Held()
    outcomes = {}
    first = _call(table.checks, outcomes, "first")
    assert table.entered.wait(LIMIT)

    late = table.checks.run(LEADER, timeout=0.05)

    assert late.state is LeftoverState.UNKNOWN
    assert len(table.finds) == 1
    assert table.checks.finished_result(LAUNCH) is None
    table.release.set()
    first.join(LIMIT)
    assert table.checks.finished_result(LAUNCH) == outcomes["first"]


def test_relaunch_waits_until_the_check_has_finished() -> None:
    table = Held()
    table.release.set()
    assert table.checks.finished_result(LAUNCH) is None

    result = table.checks.run(LEADER, timeout=5)

    assert table.checks.finished_result(LAUNCH) == result


def test_a_new_check_replaces_the_earlier_result() -> None:
    table = FakeProcesses(101)
    checks = LeftoverChecks(table)
    checks.run(LEADER, timeout=5)

    result = checks.run(LEADER, timeout=5)

    assert result.state is LeftoverState.CLEAR
    assert checks.finished_result(LAUNCH) == result


def test_a_check_that_crashed_drops_the_earlier_result() -> None:
    table = FakeProcesses()
    checks = LeftoverChecks(table)
    checks.run(LEADER, timeout=5)
    table.end_error = RuntimeError("unexpected")
    table.alive = list(FakeProcesses(101).alive)

    with pytest.raises(RuntimeError):
        checks.run(LEADER, timeout=5)

    assert checks.finished_result(LAUNCH) is None


@pytest.mark.parametrize("launch_id", [None, "", "   "])
def test_a_launch_without_an_id_records_nothing(launch_id) -> None:
    checks = LeftoverChecks(FakeProcesses(101))

    result = checks.run(LaunchIdentity(launch_id, 100, "born-100"), timeout=5)

    assert result.state is LeftoverState.UNKNOWN
    assert checks.finished_result(launch_id) is None


@pytest.mark.parametrize("timeout", [0, -1, float("nan")])
def test_a_check_without_time_keeps_the_earlier_result(timeout) -> None:
    checks = LeftoverChecks(FakeProcesses())
    earlier = checks.run(LEADER, timeout=5)

    assert checks.run(LEADER, timeout=timeout).state is LeftoverState.UNKNOWN
    assert checks.finished_result(LAUNCH) == earlier
