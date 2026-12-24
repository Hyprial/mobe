"""Which Agents run, and which addresses are published, after a daemon restart.

``restart_world`` says which parts are real.  The expected results are section
4.2 of the hc-only design: an Agent that ran is started again with its session,
one the user stopped is not, and only a stop by the user or a deletion takes an
address away.

- ``empty`` is the control: the host answers at once and has no terminal.
- The time until the Agent ran is counted from the begin of the restore round.
  "never" means not within ``waitLimit`` seconds, which the line names.
- Every case prints its ``MEASURED`` lines before it checks anything (use
  ``-rA`` to see them in a pass).
"""

from __future__ import annotations

import time

import pytest

from .restart_world import SETTLE_SECONDS, World, stand_in_for_the_codex_pair

HOST_STATES = ("absent", "starting", "empty")


@pytest.fixture
def make_world(tmp_path_factory, monkeypatch):
    built: list[World] = []

    def make(member: str = "editor", harness: str = "claude") -> World:
        world = World(tmp_path_factory.mktemp("hc"), member, harness)
        built.append(world)
        stand_in_for_the_codex_pair(monkeypatch, world)
        return world

    yield make
    for world in built:
        world.close()


def _run_once(world: World) -> None:
    """The Agent runs because a daemon restored it; that is where the case begins."""
    world.start_host()
    world.restart_daemon(watch=True)
    assert world.running() and world.stored() == "running", world.measure("before the case")


def _delete(world: World) -> None:
    preview = world.app.handle("agent.destroy.preview", {"name": "writer"})
    world.app.handle("agent.destroy", {"operationId": preview["operationId"]})


def _address_now_and_after_one_more_restart(world: World, moment: str) -> tuple[bool, bool]:
    time.sleep(SETTLE_SECONDS)
    now = world.measure(moment)["published"]
    world.reopen()
    world.restart_daemon()
    time.sleep(SETTLE_SECONDS)
    return now, world.measure(f"{moment}, one more daemon restart")["published"]


@pytest.mark.parametrize("harness", ["claude", "pi", "codex"])
@pytest.mark.parametrize("state", HOST_STATES)
def test_an_agent_that_ran_is_started_again(make_world, state, harness) -> None:
    world = make_world(harness=harness)
    world.put_host_in_state(state)
    world.restart_daemon(watch=True)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure(f"Agent ran, host {state}")
    assert seen["starts"] == 1, seen
    assert world.session in world.starts()[0], seen
    assert seen["running"], seen


@pytest.mark.parametrize("state", HOST_STATES)
def test_an_agent_the_user_stopped_is_not_started(make_world, state) -> None:
    world = make_world()
    _run_once(world)
    world.app.handle("agent.stop", {"name": "writer"})
    world.reopen()
    world.put_host_in_state(state)
    world.restart_daemon(watch=True)
    seen = world.measure(f"Agent stopped by the user, host {state}")
    assert seen["starts"] == 0 and not seen["running"], seen
    assert seen["hostStarts"] == 0, seen


@pytest.mark.parametrize("member", ["editor", "writer"], ids=["named-member", "agent-itself"])
def test_a_program_that_ended_by_itself_keeps_its_address(make_world, member) -> None:
    world = make_world(member)
    _run_once(world)
    world.end_program()
    assert world.wait(lambda: world.stored() == "stopped"), world.measure("program ended, not noticed")
    assert _address_now_and_after_one_more_restart(world, "program ended by itself") == (True, True)


@pytest.mark.parametrize(("member", "published"), [("editor", False), ("writer", True)],
                         ids=["named-member", "agent-itself"])
def test_a_stop_by_the_user_keeps_only_the_address_of_the_agent_itself(make_world, member, published) -> None:
    """A stopped Agent takes messages and sees them at its next start; only a deletion ends its address."""
    world = make_world(member)
    _run_once(world)
    world.app.handle("agent.stop", {"name": "writer"})
    assert _address_now_and_after_one_more_restart(world, "stopped by the user") == (published, published)


@pytest.mark.parametrize("member", ["editor", "writer"], ids=["named-member", "agent-itself"])
def test_a_deletion_takes_the_address_away(make_world, member) -> None:
    world = make_world(member)
    _run_once(world)
    _delete(world)
    assert _address_now_and_after_one_more_restart(world, "deleted") == (False, False)
