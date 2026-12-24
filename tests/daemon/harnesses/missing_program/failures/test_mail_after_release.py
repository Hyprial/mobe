"""What a message does for a running member when a start would be refused, and after its binding is gone (#2911).

The lifecycle start records the member's binding without a session. A refused resume of that member releases it, because
the resume writes the session. The first cases show that an arriving message does not get there: with the member running,
its row is not ``stopped``, so no start follows (``members._ended_row``); and a dormant wake exists only after a restart,
which binds with the row's session first (``_seed_agent_bindings``). The last case releases the binding by calling the
resume directly and then sends two messages, beside the same two without it. Messages are stood in for by the entries the
connector's inbox reports as pending; the program's terminal records the line typed for each.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from mobe.core.app.lifecycle import program_check
from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.app.terminals import members
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.app.terminals.notices import NOTICE
from mobe.core.domain.pac.contracts.restore import PacRestoreFacts
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor
from tests.daemon.ipc.contracts.agent.inventory.conftest import (
    app as app,
    lifecycle_host as lifecycle_host,
    managed_lifecycle as managed_lifecycle,
    pinned_binary as pinned_binary,
)
from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_message_start import _journal_rows

HOUR_MS = 60 * 60 * 1000


@pytest.fixture
def member(app, pinned_binary, lifecycle_host, tmp_path, monkeypatch):
    supervisor, pending = Supervisor(), []
    monkeypatch.setattr(members, "member_supervisor", lambda _: supervisor)
    connector = MemberTerminalConnector(app, inbox=SimpleNamespace(has_pending_work=lambda _: bool(pending)),
                                        drain_member_turns=lambda: None, supervisor_for=members.member_supervisor)
    app._member_terminal_connector = connector

    def channel(spec):
        return build_worker_channel(actor=app.agents.require(spec.name).uri, session_ref=str(uuid4()),
                                    mobe_home=app.mobe_home, state_dir=app.state_dir)

    launcher = HarnessLauncher(interactive_connectors={"claude": connector}, worker_channel_factory=channel,
                               python_delivery_gate=python_worker_delivery_gate)
    lifecycle_host(launcher.start, automatic_restore_allowed=connector.automatic_restore_allowed)
    try:
        app.handle("agent.start", {"name": "worker", "harness": "claude", "cwd": str(tmp_path)})
        row, = app.desired_state.load().harnesses
        agent = app.agents.require("worker")
        terminal, = supervisor.rows
        supervisor.report(terminal.launch_id, "idle")
        assert row.status == "running" and row.session_ref
        assert app._agent_liveness.binding(agent.uri).session_id is None
        yield SimpleNamespace(supervisor=supervisor, connector=connector, row=row, agent=agent, terminal=terminal,
                              pending=pending)
    finally:
        connector.close()


def _wait(predicate):
    deadline = time.monotonic() + 5
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.01)
    return predicate()


@contextmanager
def _wrong_answers(app, supervisor, monkeypatch):
    """The program is missing and neither query shows the running member, so a start would be refused."""

    def unread(*args):
        raise RuntimeError("cannot be read")

    with monkeypatch.context() as patch:
        patch.setattr(program_check.shutil, "which", lambda name: None)
        patch.setattr(app._harnesses, "status", lambda: ())
        patch.setattr(supervisor, "member_snapshot", unread)
        yield


def _letter(app, member, number):
    member.pending.append(number)
    app._notify_member_terminal(member.agent.uri)
    assert _wait(lambda: len(member.supervisor.sent) == number), member.supervisor.sent
    assert member.supervisor.sent[-1] == (member.terminal.ref, NOTICE)


@pytest.mark.parametrize("attached", ["attached", "not-attached"])
def test_a_message_for_a_running_member_starts_nothing_and_keeps_the_binding(app, member, monkeypatch, attached):
    binding = app._agent_liveness.binding(member.agent.uri)
    journal = _journal_rows(app)
    if attached == "not-attached":
        member.connector.notices.detach(member.agent.uri, member.connector.notices._members[member.agent.uri])

    with _wrong_answers(app, member.supervisor, monkeypatch):
        member.pending.append(1)
        app._notify_member_terminal(member.agent.uri)
        assert _wait(lambda: not member.connector.notices._busy)

    assert app._agent_liveness.binding(member.agent.uri) == binding
    assert _journal_rows(app) == journal and len(member.supervisor.launches) == 1
    assert len(member.supervisor.sent) == (1 if attached == "attached" else 0)


def test_a_refused_wake_after_a_restart_keeps_the_binding(app, member, monkeypatch):
    app._seed_agent_bindings()
    seeded = app._agent_liveness.binding(member.agent.uri)
    assert seeded.session_id == member.row.session_ref
    assert app.agents.record_activity("worker") is True
    app._pac_graph_authority = SimpleNamespace(restore_facts=lambda _: PacRestoreFacts(), close=lambda *_: True)
    later = int(time.time() * 1000) + 17 * HOUR_MS
    app._restore_now_ms = lambda: later
    with monkeypatch.context() as patch:
        patch.setattr(members, "restore_member", lambda *_: True)
        app._restore_harnesses()
    assert app.agents.projection("worker").restore_disposition is not None
    journal = _journal_rows(app)

    with _wrong_answers(app, member.supervisor, monkeypatch):
        assert not app._wake_dormant_agent("worker", reason="pending-work", new_message=True)

    assert _journal_rows(app) > journal
    after = app._agent_liveness.binding(member.agent.uri)
    assert after is not None and after.session_id == member.row.session_ref
    assert len(member.supervisor.launches) == 1


@pytest.mark.parametrize("refused", ["refused", "control"])
def test_two_messages_reach_the_running_program(app, member, monkeypatch, refused):
    if refused == "refused":
        target = replace(app._lifecycle_spec(member.row), expected_entity_token=member.agent.entity_token)
        operation = replace(LifecycleOperation.resume(f"release:{uuid4().hex}", target),
                            observed_entity_token=member.agent.entity_token)
        with _wrong_answers(app, member.supervisor, monkeypatch):
            with pytest.raises(RuntimeError):
                app._run_lifecycle_operation(operation)
        assert app._agent_liveness.binding(member.agent.uri) is None

    _letter(app, member, 1)
    _letter(app, member, 2)

    assert len(member.supervisor.launches) == 1 and not member.supervisor.removed
    assert member.supervisor.rows == (member.terminal,)
