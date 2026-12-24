"""A named member in a terminal has its network address after a daemon restart (#2853).

``restart_world`` says which parts are real.  The address is there as soon as the
daemon serves; it does not depend on the terminal host.  A member the user stopped,
or whose Agent was deleted, has none.

Every case prints one ``MEASURED`` line before it checks anything (use ``-rA`` to
see it in a pass).  When a program ends, its row is stored as stopped first; the
list of running members follows with the next look at it.
"""

from __future__ import annotations

import pytest

from .restart_world import World, stand_in_for_the_codex_pair


@pytest.fixture
def make_world(tmp_path_factory, monkeypatch):
    built: list[World] = []

    def make(harness: str) -> World:
        world = World(tmp_path_factory.mktemp("hc"), "editor", harness)
        built.append(world)
        stand_in_for_the_codex_pair(monkeypatch, world)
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
