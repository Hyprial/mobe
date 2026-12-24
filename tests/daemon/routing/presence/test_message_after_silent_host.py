"""A message to an Agent that a daemon restart could not bring back.

``restart_world`` says which parts are real.  The terminal host stays silent for
the whole restore round, which is shortened, and answers again later.  Until then
the Agent says why it does not run; the next message brings it back.
"""

from __future__ import annotations

import time

import pytest

from mobe.core.app.application import restore

from .restart_world import SETTLE_SECONDS, World

SHORT_ROUND_SECONDS = 8.0


@pytest.fixture
def world(tmp_path_factory, monkeypatch):
    monkeypatch.setattr(restore, "RESTORE_ROUND_SECONDS", SHORT_ROUND_SECONDS)
    built = World(tmp_path_factory.mktemp("hc"))
    try:
        yield built
    finally:
        built.close()


def _failed_message_starts(world: World) -> int:
    return sum(event == "member.terminal.message_start_failed" for event, _ in world.events)


@pytest.mark.parametrize("lives", [True, False], ids=["program-still-runs", "no-program"])
def test_the_next_message_brings_the_agent_back(world, lives) -> None:
    world.start_host()
    if lives:
        world.run_program_before_the_restart()
    world.host.silent = True
    world.restart_daemon()
    arrived = world.app._member_terminal_connector.message_arrived

    seen = world.measure("host silent for the whole round")
    failure = seen["agentList"][0]["startupFailure"]
    assert failure["code"] == "HARNESS_START_FAILED" and "terminal host did not answer" in failure["message"], seen
    assert not seen["running"] and seen["stored"] == "running" and seen["published"], seen

    arrived(world.address)
    assert world.wait(lambda: _failed_message_starts(world) == 1), world.measure("message, host silent")
    assert not world.running() and world.stored() == "running"

    world.host.silent = False
    arrived(world.address)
    arrived(world.address)
    world.wait(world.running)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("message, host answers")
    assert seen["running"] and seen["published"], seen
    assert "startupFailure" not in seen["agentList"][0], seen
    assert [world.session in argv for argv in world.starts()] == ([] if lives else [True]), seen


def test_an_agent_stopped_after_the_restart_is_not_brought_back(world) -> None:
    world.start_host()
    world.host.silent = True
    world.restart_daemon()
    world.host.silent = False
    assert world.app.handle("agent.stop", {"name": "writer"})["ok"]
    world.app._member_terminal_connector.message_arrived(world.address)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("message after a stop by the user")
    assert seen["starts"] == 0 and not seen["running"] and seen["stored"] is None, seen
    assert "startupFailure" not in seen["agentList"][0], seen


def test_a_program_that_ended_meanwhile_is_started_by_the_message(world, monkeypatch) -> None:
    monkeypatch.setattr(world.app, "_require_resumable_session", lambda *_args: None)
    world.start_host()
    world.run_program_before_the_restart()
    world.host.silent = True
    world.restart_daemon()
    world.host.finish_terminal(world.terminal)
    world.host.silent = False
    world.app._member_terminal_connector.message_arrived(world.address)
    world.wait(world.running)
    seen = world.measure("message after the program ended")
    assert seen["running"] and seen["starts"] == 1, seen
