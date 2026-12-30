"""A message starts an Agent whose program ended by itself, and only that very Agent (#2464).

The message reads the stored row first and starts the Agent later.  Meanwhile the
user may stop the Agent, delete it, or create another one under the same name.  A
message brings none of these back and never creates an Agent.

The change happens at one of two moments: before the start holds the gate of the
member (``before``), or after the start looked at the Agent there (``inside``).
``restart_world`` says which parts are real; the daemon, the stop, the deletion and
the start are.  A start that had to look for the program or the conversation would find
both, so nothing but the check of the Agent keeps it from running.  One new Agent has the
old conversation again, one has none (``created-again-empty``).
"""

from __future__ import annotations

import shutil
from dataclasses import replace
from threading import Event

import pytest

from ..restart_world import World


@pytest.fixture
def make_world(tmp_path_factory, monkeypatch):
    built: list[World] = []

    def make() -> World:
        world = World(tmp_path_factory.mktemp("hc"), "editor", "claude", save_models=True)
        built.append(world)
        find = shutil.which
        monkeypatch.setattr(shutil, "which", lambda name, *more, **options: (
            world.row.command[0] if name == "claude" else find(name, *more, **options)))
        world.start_host()
        world.restart_daemon(watch=True)
        assert world.running() and world.stored() == "running", world.measure("before the case")
        world.save_the_conversation()
        world.end_programs()
        assert world.wait(lambda: world.stored() == "stopped" and not world.running()), world.measure("no end was noticed")
        return world

    yield make
    for world in built:
        world.close()


def _change(world: World, what: str) -> None:
    app = world.app
    if what == "stopped":
        assert app.handle("agent.stop", {"name": "writer"})["ok"]
    if what in ("deleted", "created-again", "created-again-empty"):
        preview = app.handle("agent.destroy.preview", {"name": "writer"})
        app.handle("agent.destroy", {"operationId": preview["operationId"]})
    if what in ("created-again", "created-again-empty"):
        app.handle("agent.create", {"name": "writer"})
        session = world.session if what == "created-again" else None
        row = replace(world.row, status="stopped", session_ref=session)
        app.desired_state.upsert_harness(world.with_model(row))
        if session is not None:
            world.save_the_conversation()


def _change_during_the_start(world: World, moment: str, what: str) -> tuple[list[str], Event]:
    app, changed, over = world.app, [], Event()
    start, bring_back = app.start_agent, app._bring_back

    def change() -> None:
        _change(world, what)
        changed.append(what)

    def start_agent(params, **more):
        try:
            if moment == "before":
                change()
            return start(params, **more)
        finally:
            over.set()

    def changed_bring_back(*arguments):
        if moment == "inside":
            change()
        return bring_back(*arguments)

    app.start_agent, app._bring_back = start_agent, changed_bring_back
    return changed, over


@pytest.mark.parametrize("moment", ["before", "inside"])
@pytest.mark.parametrize("what", ["nothing", "stopped", "deleted", "created-again", "created-again-empty"])
def test_a_message_starts_only_the_agent_it_was_sent_to(make_world, what, moment) -> None:
    world = make_world()
    changed, over = _change_during_the_start(world, moment, what)
    answer = world.send("hello")
    assert over.wait(30), world.measure("the message started nothing at all", answer=answer)
    present = world.app.agents.get("writer") is not None
    if what == "nothing":
        world.wait(world.running)
    seen = world.measure(f"{what} {moment}", answer=answer, changed=changed, present=present)
    assert changed == [what], seen
    assert seen["starts"] == (2 if what == "nothing" else 1) and seen["running"] is (what == "nothing"), seen
    assert present is (what != "deleted"), seen
