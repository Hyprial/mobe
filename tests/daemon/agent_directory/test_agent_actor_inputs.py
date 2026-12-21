"""A.3 table row 1-2: agent actor mutations and destroy settlement report to the revision (#1543)."""

from __future__ import annotations

import dataclasses

import pytest

from tests.daemon.agent_directory.support import directory
from tests.support.golden.app import golden_daemon as golden_daemon


@pytest.fixture
def app(golden_daemon):
    return golden_daemon().app


def test_creating_an_agent_sends_exactly_one_agents_frame(app, tmp_path):
    with directory(app) as frames:
        app.agents.create("dir-probe", cwd=str(tmp_path))
        assert frames.count() == 1


def test_an_unchanged_agent_write_sends_none(app, tmp_path):
    agent = app.agents.create("dir-probe", cwd=str(tmp_path))
    with directory(app) as frames:
        app.agents.save(app.agents.require(agent.actor))
        assert frames.count() == 0


def test_changing_an_agent_sends_exactly_one_agents_frame(app, tmp_path):
    agent = app.agents.create("dir-probe", cwd=str(tmp_path))
    with directory(app) as frames:
        app.agents.save(dataclasses.replace(app.agents.require(agent.actor), model="other-model"))
        assert frames.count() == 1


def test_destroying_an_agent_sends_exactly_one_agents_frame(app, tmp_path):
    agent = app.agents.create("dir-probe", cwd=str(tmp_path))
    with directory(app) as frames:
        assert app.agents.destroy(agent.actor) is True
        assert frames.count() == 1


def test_a_settled_destroy_reports_its_agent():
    from mobe.core.app.composition.domains import _directory_actor
    from mobe.core.domain.cells.kinds.agent.actor.ports import AgentDestroySettled

    settled = AgentDestroySettled("c", 1, 2, "agent:x", "token", "destroyed")
    assert _directory_actor(settled) == (True, "agent:x")


def test_a_binding_sends_one_frame_and_heartbeat_refreshes_send_none(app, tmp_path):
    agent = app.agents.create("dir-probe", cwd=str(tmp_path))
    with directory(app) as frames:
        app._agent_liveness.bind(agent.uri, harness="claude", runtime="interactive", session_id="s1")
        assert frames.count() == 1
        for _ in range(5):
            app._agent_liveness.touch(agent.uri)
            app.agents.record_activity(agent.actor)
        assert frames.count() == 0


def test_an_exact_rebind_that_records_activity_sends_one_frame(app, tmp_path):
    """The event says ``changed=False`` although ``lastActiveAtMs`` moved."""
    agent = app.agents.create("dir-probe", cwd=str(tmp_path))
    rebind = lambda: app._agent_liveness.bind(  # noqa: E731
        agent.uri, harness="claude", runtime="interactive", session_id="s1")
    rebind()
    registry = app._agent_session_domains._registry
    with directory(app) as frames:
        rebind()
        assert frames.count() == 0
        now_ms = registry.now_ms
        registry.now_ms = lambda: now_ms() + 61_000
        rebind()
        assert frames.count() == 1


def test_a_rejection_published_off_the_actor_turn_touches_no_actor_state(app, tmp_path):
    from mobe.kernel import PortCommandRejected

    app.agents.create("dir-probe", cwd=str(tmp_path))
    domains = app._agent_session_domains
    with directory(app) as frames:
        domains.agent.take_revived = lambda: pytest.fail("drained outside the actor turn")
        domains.agent._events(PortCommandRejected("c", "agent", 1, -1, "BUSY", "full"))
        del domains.agent.take_revived
        assert frames.count() == 0
