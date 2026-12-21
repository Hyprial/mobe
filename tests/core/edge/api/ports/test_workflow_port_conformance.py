"""Handler and producer tests for the edge.api workflow port (#1357, #1414).

``test_routine_port_conformance.py`` covers ``isinstance`` for the workflow and
combined ports.  These tests cover who produces each member, what each handler
forwards, and the two members that replace reading the workflow service.
"""

from __future__ import annotations

from typing import Any

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.workflows import _WorkflowSurfaceMixin
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.edge.api.request_catalog.agent.relations import _workflow_runs_viewed_by
from tests.support.application_port import FakeWorkflowPort

_RENAMED = (
    "dispatch_matrix_resolve",
    "workflow_complete_or_fail",
    "workflow_expansion_plan",
    "workflow_plan",
    "workflow_remote_current",
    "workflow_start",
    "workflow_status_group",
    "workflow_worker_control",
)
_WITH_METHOD = {"workflow_complete_or_fail", "workflow_status_group", "workflow_worker_control"}
_COPIED = {"workflow_status_group"}


@pytest.mark.parametrize("name", _RENAMED)
def test_the_port_member_is_the_existing_producer(name: str) -> None:
    assert getattr(DaemonApplication, name) is getattr(_WorkflowSurfaceMixin, name)
    assert not hasattr(DaemonApplication, f"_ipc_{name}")


def test_the_fake_names_every_missing_member() -> None:
    fake = FakeWorkflowPort()
    for name in _RENAMED:
        args = ("workflow.status", {}) if name in _WITH_METHOD else ({},)
        with pytest.raises(NotImplementedError, match=f"^{name}$"):
            getattr(fake, name)(*args)
    with pytest.raises(NotImplementedError, match="^workflow_ready$"):
        fake.workflow_ready
    with pytest.raises(NotImplementedError, match="^workflow_runs$"):
        fake.workflow_runs(limit=1, viewer=None)


@pytest.mark.parametrize(
    ("method", "member"),
    [
        ("dispatch.matrix.resolve", "dispatch_matrix_resolve"),
        ("workflow.remote.current", "workflow_remote_current"),
        ("workflow.worker.stop", "workflow_worker_control"),
        ("workflow.worker.restart", "workflow_worker_control"),
        ("workflow.start", "workflow_start"),
        ("workflow.plan", "workflow_plan"),
        ("workflow.expansion.plan", "workflow_expansion_plan"),
        ("workflow.complete", "workflow_complete_or_fail"),
        ("workflow.fail", "workflow_complete_or_fail"),
        ("workflow.status", "workflow_status_group"),
        ("workflow.node.inspect", "workflow_status_group"),
        ("workflow.cancel", "workflow_status_group"),
        ("workflow.history.status", "workflow_status_group"),
        ("workflow.history.list", "workflow_status_group"),
        ("workflow.list", "workflow_status_group"),
    ],
)
def test_the_handler_only_calls_its_port_member(method: str, member: str) -> None:
    calls: list[tuple[Any, ...]] = []
    result = object()
    port = type("Port", (FakeWorkflowPort,), {member: lambda self, *args: calls.append(args) or result})()
    params = {"runId": "graph"}
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None
    assert binding.handler(port, params) is result
    assert calls == [(method, params) if member in _WITH_METHOD else (params,)]
    assert (calls[0][-1] is params) is (member not in _COPIED)


class _Service:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def list(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {"runs": []}


def test_ready_and_runs_read_the_current_workflow_service() -> None:
    app = object.__new__(_WorkflowSurfaceMixin)
    app._workflow_service = None
    assert app.workflow_ready is False
    service = app._workflow_service = _Service()
    assert app.workflow_ready is True
    assert app.workflow_runs(limit=7, viewer="agent:o:n:a") == {"runs": []}
    assert service.calls == [{"limit": 7, "viewer": "agent:o:n:a"}]


def test_runs_for_two_spellings_are_merged_newest_first_under_the_limit() -> None:
    rows = {
        "a": [{"runId": "1", "graphId": "1", "createdAtMs": 1}, {"runId": "3", "graphId": "3", "createdAtMs": 3}],
        "b": [{"runId": "3", "graphId": "3", "createdAtMs": 3}, {"runId": "2", "graphId": "2", "createdAtMs": 2}],
    }

    class Port(FakeWorkflowPort):
        def workflow_runs(self, *, limit, viewer):
            return {"runs": rows[viewer][:limit]}

    assert [run["runId"] for run in _workflow_runs_viewed_by(Port(), ("a", "b"), 2)["runs"]] == ["3", "2"]
    assert _workflow_runs_viewed_by(Port(), ("a", None), 1) == {"runs": rows["a"][:1]}
