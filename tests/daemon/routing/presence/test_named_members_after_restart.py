"""A named member in a terminal has its network address after a daemon restart (#2853).

``restart_world`` says which parts are real.  The address is there as soon as the
daemon serves; it does not depend on the terminal host.  A member the user stopped,
or whose Agent was deleted, has none.

Every case prints one ``MEASURED`` line before it checks anything (use ``-rA`` to
see it in a pass).  When a program ends, its row is stored as stopped first; the
list of running members follows with the next look at it.

``silent-first``: the host does not answer at first and does so during the restore
round.  It stays silent for the whole, shortened, round in one case.
"""

from __future__ import annotations

import time

import pytest

from mobe.core.app.application import restore

from .restart_world import SETTLE_SECONDS, World

SHORT_ROUND_SECONDS = 8.0


@pytest.fixture
def make_world(tmp_path_factory):
    built: list[World] = []

    def make(harness: str = "claude") -> World:
        world = World(tmp_path_factory.mktemp("hc"), "editor", harness)
        built.append(world)
        return world

    yield make
    for world in built:
        world.close()


@pytest.mark.parametrize("harness", ["claude", "pi", "codex"])
def test_a_named_member_has_its_address_once_the_daemon_serves(make_world, harness) -> None:
    world = make_world(harness)
    world.host_is_installed.clear()
    world.begin_restart()
    assert world.wait(world.app._restore_done.is_set)
    seen = world.measure("the daemon serves, no host yet")
    assert seen["published"] and not seen["running"] and seen["hostStarts"] == 0, seen
    world.host_is_installed.set()
    world.end_restart()
    world.wait(world.running)
    seen = world.measure("the restore round is over")
    assert seen["published"] and seen["running"], seen


@pytest.mark.parametrize("harness", ["claude", "pi", "codex"])
@pytest.mark.parametrize("end", ["stopped", "deleted"])
def test_a_named_member_the_user_stopped_or_deleted_has_none(make_world, end, harness) -> None:
    world = make_world(harness)
    world.start_host()
    world.restart_daemon(watch=True)
    assert world.running(), world.measure("before the case")
    if end == "stopped":
        world.app.handle("agent.stop", {"name": "writer"})
    else:
        preview = world.app.handle("agent.destroy.preview", {"name": "writer"})
        world.app.handle("agent.destroy", {"operationId": preview["operationId"]})
    world.reopen()
    world.restart_daemon()
    seen = world.measure(f"{end}, daemon restarted")
    assert not seen["published"] and not seen["running"], seen


def test_a_member_whose_program_ended_keeps_its_address_no_matter_when_it_ended(make_world) -> None:
    """The address is registered before the terminal is read; finding it ended then changes nothing."""
    without_daemon = make_world("claude")
    without_daemon.start_host()
    without_daemon.run_program_before_the_restart()
    without_daemon.host.finish_terminal(without_daemon.terminal)
    without_daemon.restart_daemon()
    assert without_daemon.wait(lambda: without_daemon.stored() == "stopped"), without_daemon.measure("not noticed")
    with_daemon = make_world("claude")
    with_daemon.start_host()
    with_daemon.restart_daemon(watch=True)
    with_daemon.end_program()
    assert with_daemon.wait(lambda: with_daemon.stored() == "stopped"), with_daemon.measure("not noticed")
    assert with_daemon.wait(lambda: not with_daemon.running()), with_daemon.measure("still shown as running")
    first = without_daemon.measure("ended while no daemon ran")
    second = with_daemon.measure("ended while the daemon ran")
    assert first["published"] == second["published"], (first, second)
    assert not first["running"] and not second["running"], (first, second)


def test_a_running_member_stays_reachable_while_the_host_is_silent(make_world, monkeypatch) -> None:
    monkeypatch.setattr(restore, "RESTORE_ROUND_SECONDS", SHORT_ROUND_SECONDS)
    world = make_world()
    world.start_host()
    world.run_program_before_the_restart()
    world.host.silent = True
    world.restart_daemon()
    seen = world.measure("host silent")
    assert seen["starts"] == 0 and seen["stored"] == "running", seen
    assert seen["published"], seen


@pytest.mark.parametrize("silent_first", [False, True], ids=["answers-at-once", "silent-first"])
def test_a_program_that_still_runs_is_adopted_and_reachable(make_world, silent_first) -> None:
    world = make_world()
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
def test_a_program_that_ended_is_not_shown_as_running(make_world, silent_first) -> None:
    world = make_world()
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
def test_a_program_the_host_lost_is_started_again_with_its_session(make_world, silent_first) -> None:
    world = make_world()
    world.start_host()
    if silent_first:
        world.silence_host_until_after_the_restart()
    world.restart_daemon()
    world.wait(world.running)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("host answers, no terminal")
    assert seen["starts"] == 1, seen
    assert world.session in world.starts()[0], seen
    assert seen["running"] and seen["published"], seen
