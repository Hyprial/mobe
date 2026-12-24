"""A running member whose state cannot be read, with its program gone, is refused and otherwise left as it is.

"Cannot be read counts as not running" may only lead to a refusal: never to a stopped or failed row, a removal or a
stop. A start by hand reads the harness status before it looks for the program, so it ends there. A message leaves a
running row alone. The lifecycle ensure is where the unread member is taken as not running, so it is driven on the
app's own harness port. The whole resume is run too: with the status unreadable it ends at ``agent.bind``, which gets
no answer, so it shows that nothing changes but not what the harness step's refusal would undo. That is the last case:
the queries fail on the harness port's thread only, so the earlier steps run, the ensure is refused and the resume
undoes what it did.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.composition.views import harness_launch_projection
from mobe.core.app.lifecycle import program_check
from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.app.terminals.members import start_ended_member
from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand, RemoveHarnessCommand
from mobe.kernel import LifecycleMutationRequest, ipc_errors
from tests.daemon.ipc.contracts.agent.inventory.conftest import (
    app as app,
    lifecycle_host as lifecycle_host,
    managed_lifecycle as managed_lifecycle,
    pinned_binary as pinned_binary,
)
from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_shelve_release_window import (
    interactive_member as interactive_member,
)


def _raise(*args, **kwargs):
    raise RuntimeError("nobody can read this")


@pytest.mark.parametrize("path", ["by-hand", "by-message", "ensure", "resume"])
def test_nothing_about_the_member_changes(app, interactive_member, monkeypatch, path):
    supervisor, row, _ = interactive_member
    agent = app.agents.require("worker")
    rows = app.desired_state.load().harnesses
    programs, launches = supervisor.rows, len(supervisor.launches)
    binding = app._agent_liveness.binding(agent.uri)
    sent, logged, started = [], [], []
    submit, start = app._harnesses.actor.submit, app.start_agent
    monkeypatch.setattr(app._harnesses.actor, "submit", lambda command: sent.append(command) or submit(command))
    monkeypatch.setattr(app, "start_agent", lambda params: started.append(params) or start(params))
    monkeypatch.setattr(app, "_log", lambda *args, **fields: logged.append(args))
    monkeypatch.setattr(program_check.shutil, "which", lambda name: None)
    monkeypatch.setattr(app._harnesses, "status", _raise)
    monkeypatch.setattr(supervisor, "member_snapshot", _raise, raising=False)
    assert program_check.missing_program(row.harness, row.command, row) is not None

    if path == "by-hand":
        with pytest.raises(RuntimeError):
            app.handle("agent.start", {"name": "worker", "harness": "claude"})
    elif path == "by-message":
        start_ended_member(app, agent.uri)
        assert not started
    elif path == "ensure":
        published = []
        port = app._lifecycle_domain_ports[1]
        monkeypatch.setattr(port, "_router", SimpleNamespace(publish=lambda event, **_: published.append(event)))
        monkeypatch.setattr(port, "_submit_domain", lambda request: pytest.fail("the harness was asked to start"))
        payload = EnsureHarnessCommand("guard", harness_launch_projection(row))
        port._perform(LifecycleMutationRequest("guard", "guard", "guard", None, payload))
        assert [event.code for event in published] == [ipc_errors.HARNESS_BINARY_MISSING]
        assert any("member.terminal.running_unread" in args for args in logged)
    else:
        target = replace(app._lifecycle_spec(row), expected_entity_token=agent.entity_token)
        operation = replace(LifecycleOperation.resume(f"guard:{uuid4().hex}", target),
                            observed_entity_token=agent.entity_token)
        with pytest.raises(RuntimeError):
            app._run_lifecycle_operation(operation)

    assert app.desired_state.load().harnesses == rows
    assert [item.status for item in rows] == ["running"]
    assert not [command for command in sent if isinstance(command, RemoveHarnessCommand)
                or type(command).__name__ == "StopHarnessesCommand"
                or isinstance(getattr(command, "payload", None), RemoveHarnessCommand)]
    assert supervisor.rows == programs and len(supervisor.launches) == launches and not supervisor.removed
    assert app._agent_liveness.binding(agent.uri) == binding


def test_a_resume_refused_at_the_harness_step_leaves_the_running_member(app, interactive_member, monkeypatch):
    supervisor, row, _ = interactive_member
    agent = app.agents.require("worker")
    rows = app.desired_state.load().harnesses
    programs, launches = supervisor.rows, len(supervisor.launches)
    binding = app._agent_liveness.binding(agent.uri)
    assert binding is not None
    port_thread = app._lifecycle_domain_ports[1]._thread
    asked, sent = [], []

    def only_there(real):
        def query(*args, **kwargs):
            if threading.current_thread() is port_thread:
                asked.append(real)
                _raise()
            return real(*args, **kwargs)

        return query

    submit = app._harnesses.actor.submit
    monkeypatch.setattr(app._harnesses.actor, "submit", lambda command: sent.append(command) or submit(command))
    monkeypatch.setattr(program_check.shutil, "which", lambda name: None)
    monkeypatch.setattr(app._harnesses, "status", only_there(app._harnesses.status))
    monkeypatch.setattr(supervisor, "member_snapshot", only_there(supervisor.member_snapshot))
    target = replace(app._lifecycle_spec(row), expected_entity_token=agent.entity_token)
    operation = replace(LifecycleOperation.resume(f"guard:{uuid4().hex}", target),
                        observed_entity_token=agent.entity_token)

    with pytest.raises(RuntimeError) as refused:
        app._run_lifecycle_operation(operation)

    assert refused.value.code == ipc_errors.HARNESS_BINARY_MISSING and asked
    with app._lifecycle_manager._store._state_db.read() as db:
        effects = dict(db.execute(
            "SELECT effect_name, status FROM lifecycle_effects WHERE operation_id = ? AND direction = 'forward'",
            (operation.operation_id,),
        ).fetchall())
    assert effects["agent.bind"] == "completed"
    assert app.desired_state.load().harnesses == rows
    assert not [command for command in sent if isinstance(command, RemoveHarnessCommand)
                or type(command).__name__ == "StopHarnessesCommand"
                or isinstance(getattr(command, "payload", None), RemoveHarnessCommand)]
    assert supervisor.rows == programs and len(supervisor.launches) == launches and not supervisor.removed
    after = app._agent_liveness.binding(agent.uri)
    assert after is not None
    assert (after.harness, after.runtime, after.session_id) == (binding.harness, binding.runtime, binding.session_id)
