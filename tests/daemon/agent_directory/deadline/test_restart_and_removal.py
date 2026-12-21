"""Deadlines across an actor restart on the real engines, and of agents that are gone (#1543)."""

from __future__ import annotations

import threading
import time

import pytest

from mobe.core.domain.cells.kinds.agent.state.directory_deadline import (
    AgentRowDeadlineReached, AgentRowDeadlinesCommand, DirectoryDeadline,
)
from mobe.core.domain.cells.kinds.agent.state.liveness import AgentLiveness
from mobe.kernel import ActorSpec, create_actor_host
from tests.daemon.agent_directory.support import directory
from tests.daemon.agent_directory.deadline.test_deadline import world as world
from tests.support.golden.app import golden_daemon as golden_daemon


@pytest.mark.parametrize("backend", ["native", "reference-abi"])
def test_a_timer_armed_before_a_restart_never_reaches_the_new_generation(monkeypatch, backend):
    monkeypatch.setenv("MOBE_ACTOR_BACKEND", backend)
    host = create_actor_host()
    generations, reached, notices, restarted = [], [], [], threading.Event()
    deadline = DirectoryDeadline(AgentLiveness(node_id="n"), time.monotonic)

    def factory():
        generation = len(generations) + 1
        generations.append(generation)
        deadline.restarted()
        if generation == 2:
            restarted.set()

        def handle(command):
            if command == "crash":
                raise RuntimeError("restart this actor")
            if isinstance(command, AgentRowDeadlineReached):
                reached.append((generation, command.token))
            assert deadline.receive(command)

        return handle

    cell = host.spawn(ActorSpec(name=f"deadline-{backend}", handler_factory=factory))
    try:
        deadline.watch(host.timers(), cell.handle, lambda actor=None: notices.append(actor), lambda _source: None)
        deadline.demand(True)
        cell.tell(AgentRowDeadlinesCommand({"a": (400, None)}, frozenset({"a"}), full=True))
        cell.tell("crash")
        assert restarted.wait(5)
        time.sleep(0.8)
        assert reached == [] and notices == [None]
        cell.tell(AgentRowDeadlinesCommand({"a": (100, None)}, frozenset({"a"}), full=True))
        limit = time.monotonic() + 5
        while len(notices) < 2 and time.monotonic() < limit:
            time.sleep(0.01)
        assert notices == [None, "a"] and [generation for generation, _token in reached] == [2]
    finally:
        assert host.shutdown()


def test_an_agent_missing_from_a_partial_report_leaves_no_deadline_and_no_notice(world):
    world.polled["a"] = world.now
    world.touch("a")
    world.rows(contacts=("a",), full=True)
    world.rows(a=2_000, b=60_000)
    world.liveness.release("a")
    world.rows(listed=("b",))
    deadline = world.deadline
    assert "a" not in deadline._rows and "a" not in deadline._contacts and "a" not in deadline._fresh
    world.advance(30)
    assert world.notices == []


def test_an_agent_recreated_under_the_same_id_inherits_no_deadline(world):
    world.rows(a=2_000, b=60_000)
    world.rows(listed=("b",))
    world.rows(listed=("a", "b"), a=None)
    world.advance(10)
    assert world.notices == []


def test_destroying_a_real_agent_empties_its_deadlines_and_is_not_reported_again(golden_daemon, tmp_path):
    app = golden_daemon().app
    agent = app.agents.create("dir-probe", cwd=str(tmp_path))
    app._agent_liveness.bind(agent.uri, harness="claude", runtime="interactive", session_id="s1")
    with directory(app) as frames:
        deadline = app._agent_session_domains.agent._directory_deadline
        deadline._rows[agent.uri] = time.monotonic() + 1
        assert agent.uri in deadline._fresh
        late, notice = [], deadline._notice
        deadline._notice = lambda actor=None: late.append(actor) or notice(actor)
        assert app.agents.destroy(agent.actor) is True
        assert frames.count() == 1
        assert frames.count(quiet=1.5) == 0
        assert agent.uri not in {*deadline._rows, *deadline._contacts, *deadline._fresh}
        assert late == []
