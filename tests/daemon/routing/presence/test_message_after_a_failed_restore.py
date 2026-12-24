"""An Agent the restore could not bring back, and what brings it back later.

``restart_world`` says which parts are real.  The terminal host cannot be started
during the whole restore round, which is shortened.  After it, two things can be
true when the user acts: the host answers again, or it is still absent but can be
started.  The user sends a message, or starts the Agent by hand.

Every case prints its ``MEASURED`` lines before it checks anything (use ``-rA`` to
see them in a pass).
"""

from __future__ import annotations

import time

import pytest

from mobe.core.app.application import restore

from .restart_world import SETTLE_SECONDS, World, stand_in_for_the_codex_pair

SHORT_ROUND_SECONDS = 12.0
HOST_LATER = ("answers-again", "still-absent")


@pytest.fixture
def not_restored(tmp_path_factory, monkeypatch):
    """An Agent of the given program whose restore round is over without a host."""
    monkeypatch.setattr(restore, "RESTORE_ROUND_SECONDS", SHORT_ROUND_SECONDS)
    built: list[World] = []

    def make(harness: str) -> World:
        world = World(tmp_path_factory.mktemp("hc"), harness=harness)
        built.append(world)
        stand_in_for_the_codex_pair(monkeypatch, world)
        world.host_can_start = False
        world.restart_daemon()
        seen = world.measure("the round is over, the host never answered")
        assert seen["starts"] == 0 and not seen["running"] and seen["stored"] == "running", seen
        return world

    yield make
    for world in built:
        world.close()


def _host_later(world: World, state: str) -> None:
    world.host_can_start = True
    if state == "answers-again":
        world.start_host()


@pytest.mark.parametrize("harness", ["claude", "pi", "codex"])
@pytest.mark.parametrize("state", HOST_LATER)
def test_a_new_message_starts_it(not_restored, state, harness) -> None:
    world = not_restored(harness)
    _host_later(world, state)
    answer = world.send("hello")
    world.wait(world.running)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure(f"new message, host {state}", answer=answer)
    assert answer["ok"], seen
    assert seen["running"] and seen["starts"] == 1, seen
    assert world.session in world.starts()[0], seen


@pytest.mark.parametrize("harness", ["claude", "pi", "codex"])
def test_a_start_by_hand_starts_it(not_restored, harness) -> None:
    world = not_restored(harness)
    _host_later(world, "still-absent")
    answer = world.start_by_hand()
    world.wait(world.running)
    seen = world.measure("start by hand, host still-absent", answer=answer)
    assert answer["ok"], seen
    assert seen["running"] and seen["starts"] == 1, seen
    assert world.session in world.starts()[0], seen
