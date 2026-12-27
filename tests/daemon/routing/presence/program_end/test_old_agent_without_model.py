"""After the update, a managed Agent without a saved model waits for its user (#3026).

The first daemon after the update, a message and the next daemon restart all leave
it waiting. Unread messages stay in the inbox, and ``agent.list`` reports waiting
without a startup failure. A program that still runs is taken over and goes on.

``restart_world`` says which parts are real, ``released_home`` where the rows come from.
``World.starts`` counts every start the host was asked for, also of a program that ended.
"""

from __future__ import annotations

import pytest

from ..restart_world import World
from .released_home import RELEASES, released_world

START_SECONDS = 8.0


@pytest.fixture
def make_world(tmp_path_factory):
    built: list[World] = []

    def make(harness: str, ran_in: str, release: str = "0.5.7rc3", **more) -> World:
        world = released_world(tmp_path_factory.mktemp("hc"), harness, ran_in, release, **more)
        built.append(world)
        return world

    yield make
    for world in built:
        world.close()


def _started(world: World) -> int:
    """How many programs this daemon started; each has some seconds to appear."""
    world.wait(lambda: bool(world.starts()), START_SECONDS)
    return len(world.starts())


def _unread(world: World) -> bool:
    return world.address in {row[0] for row in world.app._inbox.unfetched_recipient_stats()}


@pytest.mark.parametrize("release", RELEASES)
@pytest.mark.parametrize("ran_in", ["background", "terminal"])
@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
def test_nothing_starts_it_and_its_message_stays(make_world, harness, ran_in, release) -> None:
    world = make_world(harness, ran_in, release)
    started = {}
    world.restart_daemon()
    started["update"] = _started(world)
    before = len(world.starts())
    answer = world.send("hello")
    world.wait(lambda: len(world.starts()) > before, START_SECONDS)
    started["message"] = len(world.starts()) - before
    world.app.stop_event.set()
    world.reopen()
    world.restart_daemon()
    started["restart"] = _started(world)
    seen = world.measure("after the next restart", answer=answer, startedBy=started, programs=len(world.programs))
    row, = seen["agentList"]
    assert {"started": started, "running": seen["running"], "unread": _unread(world), "why": row.get("restoreStatus"),
            "failure": row.get("startupFailure"), "hostStarts": world.host_starts, "programs": len(world.programs)} == {
        "started": {"update": 0, "message": 0, "restart": 0}, "running": False, "unread": True,
        "why": "waiting-for-model", "failure": None, "hostStarts": 0, "programs": 0,
    }, seen


def test_a_program_that_still_runs_is_taken_over_and_goes_on(make_world) -> None:
    world = make_world("pi", "terminal", runs=True)
    program = world.programs[-1]
    world.restart_daemon()
    taken_over = world.wait(world.running)
    seen = world.measure("after the update", ended=program.poll())
    assert taken_over and program.poll() is None and not world.starts() and world.stored() == "running", seen
    assert seen["agentList"][0].get("restoreStatus") != "waiting-for-model", seen
