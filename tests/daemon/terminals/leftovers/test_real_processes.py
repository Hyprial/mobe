# These need the mechanism that hc-only step 0 has not chosen. Until then each
# one fails with LeftoverMechanismUndecided; none is skipped. The processes
# they start exit by themselves after a minute, so a failure leaves nothing
# behind for long.
"""Leftover cleanup against real processes."""

import subprocess
import sys

import pytest

from mobe.core.app.terminals.leftovers import (
    LaunchIdentity,
    LeftoverState,
    UndecidedMechanism,
    clear_leftovers,
)
from mobe.kernel import process_birth_identity

_SLEEP = "import time; time.sleep(60)"
_LEADER = (
    "import subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', sys.argv[1]], stdin=subprocess.DEVNULL,\n"
    "    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=sys.argv[2] == '1')\n"
    "print(child.pid, flush=True)\n"
    "time.sleep(60)\n"
)


def _start(*argv: str) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-c", *argv], stdout=subprocess.PIPE, text=True, start_new_session=True,
    )


def _identity(process: subprocess.Popen) -> LaunchIdentity:
    marker = process_birth_identity(process.pid)
    assert marker is not None
    return LaunchIdentity("launch-real", process.pid, marker)


def _kill(process: subprocess.Popen) -> None:
    process.kill()
    process.wait(timeout=10)
    process.stdout.close()


@pytest.mark.parametrize("own_group", ["0", "1"], ids=["same-group", "own-group"])
def test_child_that_outlives_its_leader_is_ended(own_group: str) -> None:
    leader = _start(_LEADER, _SLEEP, own_group)
    try:
        child_pid = int(leader.stdout.readline())
        identity = _identity(leader)
    finally:
        _kill(leader)

    result = clear_leftovers(identity, UndecidedMechanism(), timeout=10)

    assert result.state is LeftoverState.ENDED
    assert child_pid in {process.pid for process in result.processes}


def test_stranger_holding_the_recorded_pid_survives() -> None:
    stranger = _start(_SLEEP)
    try:
        identity = LaunchIdentity("launch-gone", stranger.pid, "proc:1")

        clear_leftovers(identity, UndecidedMechanism(), timeout=10)

        assert stranger.poll() is None
    finally:
        _kill(stranger)


def test_launch_that_left_nothing_is_clear() -> None:
    leader = _start(_SLEEP)
    try:
        identity = _identity(leader)
    finally:
        _kill(leader)

    assert clear_leftovers(identity, UndecidedMechanism(), timeout=10).state is LeftoverState.CLEAR
