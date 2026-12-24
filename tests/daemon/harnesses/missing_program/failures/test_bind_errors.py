"""A status query that raises inside the Agent actor fails that one request, at once.

The bind step of a resume asks whether the member's binding is alive. The query raises only inside that turn, found by
the turn method on the stack, so the same file runs on a tree without this package's other cases. The caller waits five
seconds for the Agent actor, so an answer in under two is a refusal and not that wait ending. The engine restarts an actor
whose turn raises and quarantines it on the fourth failure in a minute, which the last case drives.
"""

from __future__ import annotations

import sys
import time
from dataclasses import replace
from uuid import uuid4

import pytest

from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.kernel import ipc_errors
from tests.daemon.ipc.contracts.agent.inventory.conftest import (
    app as app,
    lifecycle_host as lifecycle_host,
    managed_lifecycle as managed_lifecycle,
    pinned_binary as pinned_binary,
)
from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_shelve_release_window import (
    interactive_member as interactive_member,
)

MARKER = "value-that-must-not-be-shown"
SOON = 2.0


def _inside_bind_turn() -> bool:
    frame = sys._getframe()
    while frame is not None:
        code = frame.f_code
        if code.co_name == "_lifecycle" and code.co_filename.endswith("_generation_ops.py"):
            return True
        frame = frame.f_back
    return False


def _failing_queries(app, monkeypatch):
    real, raised = app._harnesses.status, []

    def status(*args, **kwargs):
        if _inside_bind_turn():
            raised.append(True)
            raise RuntimeError(MARKER)
        return real(*args, **kwargs)

    monkeypatch.setattr(app._harnesses, "status", status)
    return raised


def _resume(app, row):
    agent = app.agents.require("worker")
    target = replace(app._lifecycle_spec(row), expected_entity_token=agent.entity_token)
    operation = replace(LifecycleOperation.resume(f"bind:{uuid4().hex}", target),
                        observed_entity_token=agent.entity_token)
    started = time.monotonic()
    with pytest.raises(RuntimeError) as refused:
        app._run_lifecycle_operation(operation)
    return refused.value, time.monotonic() - started


def _bind_for(app, name):
    actor = app.agents.require(name).uri
    binding = app._agent_liveness.binding(actor)
    session = str(uuid4()) if binding is None else binding.session_id
    runtime = "headless" if binding is None else binding.runtime
    started = time.monotonic()
    bound = app._agent_liveness.bind(actor, harness="claude", runtime=runtime, session_id=session)
    assert bound.session_id == session
    return time.monotonic() - started


def test_a_query_that_raises_refuses_at_once_and_the_actor_serves_on(app, interactive_member, monkeypatch, caplog):
    _, row, _ = interactive_member
    app.agents.create("other")
    raised = _failing_queries(app, monkeypatch)

    error, took = _resume(app, row)

    assert raised and took < SOON, took
    assert error.code == ipc_errors.LIFECYCLE_DOMAIN_FAILED
    assert "RuntimeError" in str(error) and MARKER not in str(error)
    assert MARKER not in caplog.text
    monkeypatch.undo()
    assert _bind_for(app, "worker") < SOON
    assert _bind_for(app, "other") < SOON


def test_four_failures_in_a_minute_do_not_stop_the_agent_actor(app, interactive_member, monkeypatch):
    _, row, _ = interactive_member
    app.agents.create("other")
    raised = _failing_queries(app, monkeypatch)

    for _ in range(4):
        _resume(app, row)

    assert len(raised) >= 4
    assert _bind_for(app, "other") < SOON
