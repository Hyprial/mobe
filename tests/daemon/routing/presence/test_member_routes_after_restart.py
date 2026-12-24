"""What a named member of an Agent looks like after its daemon was restarted.

``restart_world`` says which parts are real.  No test calls a start, a stop or a
restore by hand after the daemon was restarted.

- ``silent-first``: the host does not answer at first and does so during the
  restore round.  It stays silent for the whole round in one case, whose round is
  shortened.
- Every case prints one ``MEASURED`` line (use ``-rA`` to see it in a pass).
- Which states of the terminal host an Agent survives, and which addresses stay
  published, is in ``test_restart_and_host_states``.
"""

from __future__ import annotations

import time

import pytest

from mobe.core.app.application import restore

from .restart_world import SETTLE_SECONDS, World

SHORT_ROUND_SECONDS = 8.0


@pytest.fixture
def world(tmp_path_factory, request):
    built = World(tmp_path_factory.mktemp("hc"), getattr(request, "param", "editor"))
    try:
        yield built
    finally:
        built.close()


def test_a_running_member_stays_reachable_while_the_host_is_silent(world, monkeypatch) -> None:
    monkeypatch.setattr(restore, "RESTORE_ROUND_SECONDS", SHORT_ROUND_SECONDS)
    world.start_host()
    world.run_program_before_the_restart()
    world.host.silent = True
    world.restart_daemon()
    seen = world.measure("host silent")
    assert seen["starts"] == 0 and seen["stored"] == "running", seen
    assert seen["published"], seen


@pytest.mark.parametrize("silent_first", [False, True], ids=["answers-at-once", "silent-first"])
def test_a_program_that_still_runs_is_adopted_and_reachable(world, silent_first) -> None:
    world.start_host()
    world.run_program_before_the_restart()
    if silent_first:
        world.silence_host_until_after_the_restart()
    world.restart_daemon()
    world.wait(world.running)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("host answers, program runs")
    assert seen["starts"] == 0, seen
    assert seen["running"], seen
    assert seen["published"], seen


@pytest.mark.parametrize("silent_first", [False, True], ids=["answers-at-once", "silent-first"])
def test_a_program_that_ended_is_not_shown_as_running(world, silent_first) -> None:
    world.start_host()
    world.run_program_before_the_restart()
    if silent_first:
        world.silence_host_until_after_the_restart()
    world.host.finish_terminal(world.terminal)
    world.restart_daemon()
    world.wait(lambda: world.stored() != "running")
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("host answers, program ended")
    assert seen["starts"] == 0 and not seen["running"], seen
    assert seen["stored"] == "stopped", seen


@pytest.mark.parametrize("silent_first", [False, True], ids=["answers-at-once", "silent-first"])
def test_a_program_the_host_lost_is_started_again_with_its_session(world, silent_first) -> None:
    world.start_host()
    if silent_first:
        world.silence_host_until_after_the_restart()
    world.restart_daemon()
    _assert_started_again(world, "host answers, no terminal")


@pytest.mark.parametrize("world", ["editor", "writer"], indirect=True, ids=["named-member", "agent-itself"])
def test_after_a_machine_restart_a_member_that_ran_is_started_again(world) -> None:
    world.restart_daemon()
    _assert_started_again(world, "no host after a machine restart")


def _assert_started_again(world: World, moment: str) -> None:
    world.wait(world.running)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure(moment)
    assert seen["starts"] == 1, seen
    assert world.session in world.starts()[0], seen
    assert seen["running"] and seen["published"], seen
