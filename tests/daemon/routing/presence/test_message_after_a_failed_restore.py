"""An Agent the restore could not bring back, and what brings it back later.

``restart_world`` says which parts are real.  The terminal host cannot be started
during the whole restore round, which is shortened.  After it, two things can be
true when the user acts: the host answers again, or it is still absent but can be
started.  The user sends a message, or starts the Agent by hand.

Until then the Agent list says why the Agent does not run and names the exact
command for it.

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

    def make(harness: str, member: str = "editor") -> World:
        world = World(tmp_path_factory.mktemp("hc"), member, harness)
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


@pytest.mark.parametrize(("harness", "member", "command"), [
    ("claude", "editor", "mobe agent start claude --name writer --member editor"),
    ("pi", "editor", "mobe agent start pi --name writer --member editor"),
    ("codex", "editor", "mobe agent start codex --name writer --member editor"),
    ("claude", "writer", "mobe agent start claude --name writer"),
])
def test_the_list_says_why_it_does_not_run_and_how_to_start_it(not_restored, harness, member, command) -> None:
    world = not_restored(harness, member)
    seen = world.measure("reason in the list")
    failure = seen["agentList"][0]["startupFailure"]
    assert failure["code"] == "HARNESS_START_FAILED", seen
    assert "the terminal host did not answer" in failure["message"], seen
    assert f"`{command}`" in failure["message"], seen
    logged = [fields["detail"] for event, fields in world.events if event == "member.terminal.not_restored"]
    assert logged == [failure["message"]], seen
    assert seen["hostStarts"] == 1, seen


def test_an_agent_stopped_afterwards_gives_no_reason_and_is_not_started_by_a_message(not_restored) -> None:
    world = not_restored("claude")
    _host_later(world, "answers-again")
    assert world.app.handle("agent.stop", {"name": "writer"})["ok"]
    answer = world.send("hello")
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("message after a stop by the user", answer=answer)
    assert seen["starts"] == 0 and not seen["running"] and seen["stored"] != "running", seen
    assert "startupFailure" not in seen["agentList"][0], seen


def test_two_messages_start_it_once(not_restored) -> None:
    world = not_restored("claude")
    _host_later(world, "still-absent")
    world.send("first")
    world.send("second")
    world.wait(world.running)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("two messages")
    assert seen["running"] and seen["starts"] == 1, seen
    assert "startupFailure" not in seen["agentList"][0], seen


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
