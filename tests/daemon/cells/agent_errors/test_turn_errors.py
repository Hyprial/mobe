"""An unexpected error in an Agent actor turn answers that request at once and leaves the actor serving.

Each case puts the error into one place a turn reaches. ``LIFECYCLE_DOMAIN_FAILED`` says the step was not done, and is
answered only when the error is raised by a check that runs before anything is written. Every other place answers
``SUBMIT_OUTCOME_UNKNOWN``. The caller waits five seconds for the actor, so an answer in under two is a reply and not that
wait ending. The engine quarantines an actor on the fourth failed turn in a minute, so each case fails five times and then
asks for something else.
"""

from __future__ import annotations

import time
from uuid import uuid4

import pytest

from mobe.core.domain.cells.kinds.agent.actor import _generation_ops
from mobe.core.domain.cells.kinds.agent.actor.ports import (
    AgentDestroySettled,
    AgentMutationCompleted,
    BindAgentCommand,
    RecordAgentActivityCommand,
    SettleAgentDestroyCommand,
)
from mobe.core.domain.cells.kinds.agent.registry import AgentRegistry
from mobe.core.domain.cells.kinds.agent.state.liveness import AgentLiveness
from mobe.kernel import ipc_errors
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
    application,
)

MARKER = "value-that-must-not-be-shown"
SOON = 2.0
TIMES = 5


@pytest.fixture
def app(tmp_path):
    built = application(tmp_path)
    built.agents.create("worker")
    built.agents.create("other")
    for index in range(TIMES):
        built.agents.create(f"args-{index}")
    built.unused = iter(range(TIMES))
    return built


def _call(app, command, expected=AgentMutationCompleted):
    return app._agent_session_domains.call_agent(command, expected)


def _bind(app, name="worker"):
    actor = app.agents.require(name).uri
    return _call(app, BindAgentCommand(f"test:{uuid4().hex}", actor, "claude", "interactive", str(uuid4())))


def _set_args(app, name=None):
    agent = app.agents.require(name or f"args-{next(app.unused)}")
    app.agents.set_harness_args(
        agent.actor, harness="claude", args=("--verbose",), expected_harness_args=agent.harness_args,
        operator="test", reason=None, correlation_id=f"test:{uuid4().hex}",
    )


def _settle(app):
    _call(app, SettleAgentDestroyCommand(f"test:{uuid4().hex}", "gone", uuid4().hex), AgentDestroySettled)


def _create(app):
    app.agents.create(f"new-{uuid4().hex[:8]}")


def _workspace(app):
    app._agent_session_domains.agent.prepare_workspace(app.agents.require("worker").actor)


NOT_DONE = ipc_errors.LIFECYCLE_DOMAIN_FAILED
UNKNOWN = ipc_errors.SUBMIT_OUTCOME_UNKNOWN
PLACES = {
    "bind-check-before-any-write": (AgentLiveness, "live_binding", _bind, NOT_DONE),
    "bind-after-the-write": (_generation_ops, "_refresh_projection", _bind, UNKNOWN),
    "harness-args": (_generation_ops, "_refresh_projection", _set_args, UNKNOWN),
    "destroy-settled": (_generation_ops, "_refresh_projection", _settle, UNKNOWN),
    "home-claim": (AgentRegistry, "prepare_create_command", _create, UNKNOWN),
    "home-completed": (AgentRegistry, "commit_create_record", _create, UNKNOWN),
    "home-access-completed": (AgentRegistry, "confirm_home_authority", _workspace, UNKNOWN),
}


@pytest.mark.parametrize("place", PLACES)
def test_each_request_is_answered_and_the_actor_serves_on(app, monkeypatch, caplog, place):
    owner, name, request, expected = PLACES[place]
    raised = []

    def fail(*args, **kwargs):
        raised.append(True)
        raise RuntimeError(MARKER)

    monkeypatch.setattr(owner, name, fail)
    for _ in range(TIMES):
        started = time.monotonic()
        with pytest.raises(Exception) as refused:
            request(app)
        assert time.monotonic() - started < SOON
        assert refused.value.code == expected, refused.value
        assert MARKER not in str(refused.value)
    assert len(raised) == TIMES
    assert MARKER not in caplog.text

    monkeypatch.undo()
    started = time.monotonic()
    _bind(app, "other")
    _create(app)
    assert time.monotonic() - started < SOON


def test_what_was_written_is_read_after_the_next_turn(app, monkeypatch):
    real = _generation_ops._refresh_projection
    raised = []

    def once(*args):
        if not raised:
            raised.append(True)
            raise RuntimeError(MARKER)
        return real(*args)

    monkeypatch.setattr(_generation_ops, "_refresh_projection", once)
    with pytest.raises(Exception) as refused:
        _set_args(app, "worker")
    assert refused.value.code == UNKNOWN

    _bind(app, "other")

    assert dict(app.agents.require("worker").harness_args) == {"claude": ("--verbose",)}


def test_a_registry_that_cannot_grow_answers_and_serves_again_once_it_can(app, caplog):
    """SQLite's own "database or disk is full", from a page limit on the real registry file."""

    database = app._agent_session_domains.agent._registry._db
    actor = app.agents.require("worker").uri
    pages = database.execute("PRAGMA page_count").fetchone()[0]
    database.execute(f"PRAGMA max_page_count = {pages}")

    for _ in range(TIMES):
        started = time.monotonic()
        with pytest.raises(Exception) as refused:
            _call(app, BindAgentCommand(f"test:{uuid4().hex}", actor, "claude", "interactive", "s" * 400_000))
        assert time.monotonic() - started < SOON
        assert refused.value.code == UNKNOWN, refused.value
        assert "OperationalError" in str(refused.value)
        assert "database or disk is full" not in str(refused.value)
    assert "database or disk is full" not in caplog.text

    database.execute("PRAGMA max_page_count = 1073741823")

    _bind(app, "worker")
    _call(app, RecordAgentActivityCommand(f"test:{uuid4().hex}", actor))
    _bind(app, "other")
    assert app._agent_liveness.binding(actor) is not None


def test_an_error_after_the_answer_does_not_replace_it(app, monkeypatch):
    events = app._agent_session_domains._agent_events
    real = events.publish
    published = []

    def publish_then_fail(event):
        real(event)
        published.append(event)
        if len(published) == 1:
            raise RuntimeError(MARKER)

    monkeypatch.setattr(events, "publish", publish_then_fail)

    completed = _bind(app)

    assert completed.changed and published[0] == completed
    assert [type(event).__name__ for event in published] == ["AgentMutationCompleted", "PortCommandRejected"]
    _bind(app, "other")
