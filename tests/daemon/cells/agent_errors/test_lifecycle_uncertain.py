"""A bind that was written and then failed is retried under the same token, and a later failure still undoes it.

The error is raised once, after the registry committed the bind. The lifecycle manager is told the outcome is unknown, so
it sends the step again, the Agent actor finds the receipt and completes it. In the second case the harness step is then
refused, and the undo releases the binding the operation made.
"""

from __future__ import annotations

import time
from dataclasses import replace
from uuid import uuid4

import pytest

from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.domain.cells.kinds.agent.actor import _generation_ops
from mobe.kernel import PortAdmission, ipc_errors
from tests.daemon.ipc.contracts.agent.inventory.conftest import (
    app as app,
    lifecycle_host as lifecycle_host,
    managed_lifecycle as managed_lifecycle,
    pinned_binary as pinned_binary,
)
from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_shelve_release_window import (
    interactive_member as interactive_member,
)


def _bound(app, uri):
    return app._agent_liveness.binding(uri)


def _resume_that_fails_once_after_the_bind(app, row, monkeypatch):
    agent = app.agents.require("worker")
    app._agent_liveness.release(agent.uri)
    assert _bound(app, agent.uri) is None
    real = _generation_ops._GenerationOpsMixin._finish_lifecycle
    raised = []

    def once(self, request, provenance, operation, **kwargs):
        if operation == "bind" and not raised:
            raised.append(True)
            raise RuntimeError("after the write")
        return real(self, request, provenance, operation, **kwargs)

    monkeypatch.setattr(_generation_ops._GenerationOpsMixin, "_finish_lifecycle", once)
    target = replace(app._lifecycle_spec(row), expected_entity_token=agent.entity_token)
    operation = replace(LifecycleOperation.resume(f"uncertain:{uuid4().hex}", target),
                        observed_entity_token=agent.entity_token)
    return agent, operation, raised


def test_the_retry_finds_the_receipt_and_completes(app, interactive_member, monkeypatch):
    supervisor, row, _ = interactive_member
    agent, operation, raised = _resume_that_fails_once_after_the_bind(app, row, monkeypatch)
    launched = len(supervisor.launches)
    writes = []
    real_bind = app._agent_liveness.bind

    def counted(*args, **kwargs):
        writes.append(args)
        return real_bind(*args, **kwargs)

    monkeypatch.setattr(app._agent_liveness, "bind", counted)

    app._run_lifecycle_operation(operation)

    print("MEASURED binding writes", len(writes), "programs started", len(supervisor.launches) - launched)
    assert raised and _bound(app, agent.uri) is not None
    assert (len(writes), len(supervisor.launches) - launched) == (1, 0)


def test_asking_stops_at_the_operation_deadline_and_says_the_result_is_not_known(
    app, interactive_member, monkeypatch
):
    """The deadline is the lifecycle operation's own, 70 s in the product; here it is 2 s."""

    _, row, _ = interactive_member
    _, operation, _ = _resume_that_fails_once_after_the_bind(app, row, monkeypatch)
    asked = []

    def always(self, request, provenance, operation, **kwargs):
        asked.append(request.attempt_token)
        raise RuntimeError("never answers")

    monkeypatch.setattr(_generation_ops._GenerationOpsMixin, "_finish_lifecycle", always)
    monkeypatch.setattr(app._lifecycle_manager._effects_engine, "_operation_deadline", 2.0)

    with pytest.raises(Exception) as refused:
        app._run_lifecycle_operation(operation)
    count = len(asked)
    time.sleep(1.0)

    print("MEASURED asks", count, "after a further second", len(asked))
    assert refused.value.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN, refused.value
    assert len(set(asked)) == 1 and 1 < count <= 12 and len(asked) == count


def test_a_later_failure_undoes_the_bind_that_was_retried(app, interactive_member, monkeypatch):
    _, row, _ = interactive_member
    agent, operation, raised = _resume_that_fails_once_after_the_bind(app, row, monkeypatch)
    monkeypatch.setattr(app._lifecycle_domain_ports[1], "_submit_domain", lambda request: PortAdmission.OVERLOADED)

    with pytest.raises(RuntimeError) as refused:
        app._run_lifecycle_operation(operation)

    assert refused.value.code == "PORT_OVERLOADED", refused.value
    assert raised and _bound(app, agent.uri) is None
