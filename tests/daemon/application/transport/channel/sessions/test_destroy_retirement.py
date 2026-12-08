"""A destroy retires an agent's session refs; the fence keeps them terminal.

Decisions:
- S9 removed ``session.register``/``unregister``/``heartbeat``/``refresh``.
  The refs an incarnation held are now the ones its member launches recorded
  in its session-ref history (``record_session_ref``, which the start hook
  ``_supersede_earlier_member_refs`` calls); ``_held`` writes that fact
  directly, so a destroy has no running member to stop and needs no
  lifecycle manager.  A destroy retires that history and the worker ref.
- The fence is probed with the ``message.pending.list`` request a carrier
  signs with its ref; it runs the same retired-ref check a register ran
  first.  A ref that must sign again is served by a member
  (``bring_member_online``).
- The cases that pinned register itself (registration at a dead or unknown
  id, never auto-creating on register, register-time supersede, unregister
  before destroy, the refresh/heartbeat entry points, register/destroy races)
  left with the methods.
"""

from __future__ import annotations

from tests.support.agent_destroy import destroy_agent

from pathlib import Path

import pytest

from mobe.core.app.application import DaemonRequestError
from mobe.core.runtime.agent.desired_state import InteractiveSession
from tests.support.members import bring_member_online

from ..support import (
    CANONICAL,
    FakeInbox,
    application,
    official_address,
    pending_message,
)
from ..support import _close_application_domains as _close_application_domains


def _assert_superseded(call) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(DaemonRequestError) as failure:
        call()
    assert failure.value.code == "SESSION_SUPERSEDED"
    assert "destroyed" in str(failure.value)


def _held(app, name: str, *session_refs: str) -> None:  # type: ignore[no-untyped-def]
    if app.agents.get(name) is None:
        app.handle("agent.create", {"name": name})
    agent = app.agents.require(name)
    for session_ref in session_refs:
        app.agents.record_session_ref(agent.uri, agent.entity_token, session_ref)


def _pending(app, actor: str, session_ref: str) -> object:  # type: ignore[no-untyped-def]
    return app.handle(
        "message.pending.list", {"actor": actor, "sessionRef": session_ref}
    )


def test_destroyed_session_is_terminal_for_fenced_calls(
    tmp_path: Path,
) -> None:
    app = application(tmp_path, FakeInbox(pending_message()))
    _held(app, "alice", "session-a")
    address = official_address(app)

    destroyed = destroy_agent(app, "alice")

    assert destroyed["destroyed"] is True
    assert app.agents.get("alice") is None
    assert app._agent_session_domains.session.read_session(address) is None
    _assert_superseded(lambda: _pending(app, "alice", "session-a"))
    assert app.agents.get("alice") is None
    assert app._agent_session_domains.session.read_session(address) is None


def test_destroyed_session_remains_terminal_after_store_reopen(tmp_path: Path) -> None:
    first = application(tmp_path, FakeInbox(pending_message()))
    _held(first, "alice", "session-a")
    address = official_address(first)
    destroy_agent(first, "alice")

    restarted = application(tmp_path, FakeInbox(pending_message()))

    _assert_superseded(lambda: _pending(restarted, "alice", "session-a"))
    assert restarted.agents.get("alice") is None
    assert restarted._agent_session_domains.session.read_session(address) is None


def test_plain_recreate_does_not_release_refs_but_exact_release_releases_one(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    app = application(tmp_path, FakeInbox(pending_message()))
    _held(app, "alice", "session-a")
    monkeypatch.setattr(app, "_worker_session_ref", lambda actor: "session-b")
    old = app.agents.require("alice")

    destroy_agent(app, "alice")
    app.handle("agent.create", {"name": "alice"})
    assert app.agents.require("alice").agent_id != old.agent_id

    _assert_superseded(lambda: _pending(app, "alice", "session-a"))
    _assert_superseded(lambda: _pending(app, "alice", "session-b"))
    registry = app._agent_session_domains._registry
    assert registry.release_retired_session_ref(old.uri, "session-a") is True
    assert registry.is_session_ref_retired(old.uri, "session-a") is False
    assert registry.is_session_ref_retired(old.uri, "session-b") is True
    monkeypatch.undo()
    bring_member_online(app, "alice", "session-a", cwd="/work/alice", create=False)
    assert _pending(app, "alice", "session-a")["ok"] is True
    _assert_superseded(lambda: _pending(app, "alice", "session-b"))


def test_destroy_retires_managed_worker_session_ref(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    app = application(tmp_path, FakeInbox(pending_message()))
    app.handle("agent.create", {"name": "alice"})
    monkeypatch.setattr(app, "_worker_session_ref", lambda actor: "worker-ref")

    destroy_agent(app, "alice")

    assert app._agent_session_domains._registry.is_session_ref_retired(
        CANONICAL, "worker-ref"
    ) is True
    _assert_superseded(lambda: _pending(app, "alice", "worker-ref"))
    assert app.agents.get("alice") is None


def test_a_destroyed_agents_session_cannot_be_resumed_onto_a_different_agent(
    tmp_path: Path,
) -> None:
    """Accepted consequence of the incarnation-keyed fence (2026-11-19).

    A ref retired by a destroy is refused for every agent whose own live
    session history does not hold it, so ``--resume <destroyed agent's ref>``
    under another name is refused.
    """

    app = application(tmp_path, FakeInbox(pending_message()))
    _held(app, "alice", "session-a")
    destroy_agent(app, "alice")

    for actor in ("bob", "agent:op:node-1:carol"):
        _assert_superseded(lambda: _pending(app, actor, "session-a"))
    assert app.agents.get("bob") is None
    assert app.agents.get("carol") is None
    app.handle("agent.create", {"name": "bob"})
    with pytest.raises(DaemonRequestError) as refused:
        _pending(app, "bob", "session-a")
    assert refused.value.code == "SESSION_SUPERSEDED"
    assert "agent bob was destroyed" not in str(refused.value)
    assert "the agent that held it was destroyed" in str(refused.value)
    assert app._agent_session_domains.session.read_sessions() == ()


def test_failed_destroy_rolls_back_only_its_retired_refs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    app = application(tmp_path, FakeInbox(pending_message()))
    agent = app.agents.create("alice")
    app.agents.retire_session_refs(
        agent.uri,
        agent.entity_token,
        ("previously-retired",),
        reason="earlier-destroy",
        destroy_attempt="earlier-attempt",
    )
    _held(app, "alice", "session-a")

    def fail_after_retirement(_agent) -> tuple[str, ...]:  # type: ignore[no-untyped-def]
        raise RuntimeError("injected destroy failure")

    monkeypatch.setattr(app, "_remove_agent_routines", fail_after_retirement)

    with pytest.raises(RuntimeError, match="injected destroy failure"):
        destroy_agent(app, "alice")

    assert app.agents.get("alice") is not None
    assert app.agents.is_session_ref_retired(CANONICAL, "session-a") is False
    assert app.agents.is_session_ref_retired(CANONICAL, "previously-retired") is True
    bring_member_online(app, "alice", "session-a", cwd="/work/alice", create=False)
    assert _pending(app, "alice", "session-a")["ok"] is True


def test_startup_seed_skips_a_retired_persisted_session(tmp_path: Path) -> None:
    first = application(tmp_path, FakeInbox(pending_message()))
    first.handle("agent.create", {"name": "alice"})
    agent = first.agents.require("alice")
    first.desired_state.register_interactive(
        InteractiveSession(
            actor=agent.uri,
            cwd="/work/alice",
            command=("claude",),
            source="claude-channel",
            session_ref="session-a",
            runtime="claude_interactive",
        )
    )
    first.agents.retire_session_refs(
        agent.uri,
        agent.entity_token,
        ("session-a",),
        reason="test-retirement",
        destroy_attempt="seed-test-attempt",
    )

    restarted = application(tmp_path, FakeInbox(pending_message()))
    persisted = restarted.desired_state.load().interactive_sessions[0]
    assert restarted.agents.is_session_ref_retired(CANONICAL, "session-a") is True
    assert (
        restarted.agents.is_session_ref_retired(
            persisted.actor, persisted.session_ref
        )
        is True
    )
    restarted._seed_agent_bindings()

    assert restarted._agent_liveness.binding(agent.uri) is None
