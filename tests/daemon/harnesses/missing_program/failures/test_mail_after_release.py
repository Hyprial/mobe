"""What a message does for a running member when a start would be refused, and after its binding is gone (#2911).

The lifecycle start records the member's binding without a session. A refused resume of that member releases it, because
the resume writes the session. The first cases show that an arriving message does not get there: with the member running,
its row is not ``stopped``, so no start follows (``members._ended_row``); and a dormant wake exists only after a restart,
which binds with the row's session first (``_seed_agent_bindings``). The last case releases the binding by calling the
resume directly and then sends two messages, beside the same two without it. Messages are stood in for by the entries the
connector's inbox reports as pending; the program's terminal records the line typed for each.

The line only tells the program to read. The last case therefore puts two messages into a real inbox and, after the same
release, reads and answers them with the actor and session ref the member's own channel was launched with. Those requests
are fenced by the session ref the harness serves (``_fence_interactive_session``); the case records that neither reading
of the binding is asked for while they run.
"""

from __future__ import annotations

import json
import time
import traceback
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from mobe.core.app.lifecycle import program_check
from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.app.terminals import members
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.app.terminals.notices import NOTICE
from mobe.core.domain.messaging.inbox import InboxService
from mobe.core.domain.pac.contracts.restore import PacRestoreFacts
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from tests.support.restore_round import restore_harnesses
from tests.daemon.application.transport.channel.support import LoopbackTransport
from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor
from tests.daemon.ipc.contracts.agent.inventory.conftest import (
    app as app,
    lifecycle_host as lifecycle_host,
    managed_lifecycle as managed_lifecycle,
    pinned_binary as pinned_binary,
)
from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_message_start import _journal_rows
from tests.support.runtime.cell_delivery import AdmittingCellDelivery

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


def _release_by_a_refused_resume(app, member, monkeypatch):
    target = replace(app._lifecycle_spec(member.row), expected_entity_token=member.agent.entity_token)
    operation = replace(LifecycleOperation.resume(f"release:{uuid4().hex}", target),
                        observed_entity_token=member.agent.entity_token)
    with _wrong_answers(app, member.supervisor, monkeypatch):
        with pytest.raises(RuntimeError):
            app._run_lifecycle_operation(operation)
    assert app._agent_liveness.binding(member.agent.uri) is None


def _own_channel(member):
    """The actor and session ref the member's program signs its requests with."""

    argv, _ = member.supervisor.launches[0]
    config = json.loads(Path(argv[argv.index("--mcp-config") + 1]).read_bytes())
    args = config["mcpServers"]["mobe"]["args"]
    return {"from": args[args.index("--actor") + 1], "sessionRef": args[args.index("--session-ref") + 1]}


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
    app.agents.record_activity("worker")
    app._pac_graph_authority = SimpleNamespace(restore_facts=lambda _: PacRestoreFacts(), close=lambda *_: True)
    later = int(time.time() * 1000) + 17 * HOUR_MS
    app._restore_now_ms = lambda: later
    with monkeypatch.context() as patch:
        patch.setattr(members, "restore_member", lambda *_: True)
        restore_harnesses(app)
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
        _release_by_a_refused_resume(app, member, monkeypatch)

    _letter(app, member, 1)
    _letter(app, member, 2)

    assert len(member.supervisor.launches) == 1 and not member.supervisor.removed
    assert member.supervisor.rows == (member.terminal,)


@pytest.mark.parametrize("refused", ["refused", "control"])
def test_the_member_reads_both_messages_once_and_answers_as_itself(app, member, monkeypatch, tmp_path, refused):
    stood_in = app._inbox
    transport = LoopbackTransport()
    inbox = InboxService(tmp_path / "mail.sqlite3", transport)
    transport.service = inbox
    app._inbox = inbox
    monkeypatch.setattr(app, "_cell_delivery", AdmittingCellDelivery(), raising=False)
    monkeypatch.setattr(app, "_presence", SimpleNamespace(
        actor_online=lambda _: False, is_blocked=lambda _: False, online_actors=lambda: (), online_mailboxes=lambda: ()))
    try:
        app.agents.create("asker")
        asker = app.agents.require("asker").uri
        sent = []
        for text in ("first", "second"):
            result = app.handle("message.send", {"from": asker, "to": [member.agent.uri], "summary": text, "message": text})
            delivery, = result["deliveries"]
            assert delivery["accepted"] is True, delivery
            sent.append(delivery["messageId"])
        if refused == "refused":
            _release_by_a_refused_resume(app, member, monkeypatch)
        own = _own_channel(member)
        assert own == {"from": member.agent.uri, "sessionRef": member.row.session_ref}

        read = []
        for name in ("binding", "live_binding"):
            real = getattr(app._agent_liveness, name)
            monkeypatch.setattr(app._agent_liveness, name, lambda actor, real=real, name=name: (
                read.append((name, traceback.format_stack(limit=4)[0])), real(actor))[1])
        shown = app.handle("message.pending.batch", dict(own))
        assert sorted(item["messageId"] for item in shown["items"]) == sorted(sent), shown
        again = app.handle("message.pending.batch", {**own, "afterCursor": shown["cursor"]})
        assert again["items"] == [], again
        answered = app.handle("message.reply", {**own, "messageId": sent[0], "summary": "done", "message": "done"})
        assert answered["acknowledged"] is True, answered
        assert read == []

        answer, = inbox.pending_messages(asker)
        assert (answer.sender, answer.intent) == (member.agent.uri, "reply")
    finally:
        app._inbox = stood_in
        inbox.close()
