"""Runtime conformance tests for edge.api routine and workflow ports."""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.edge.api.interface import RoutinePort, WorkflowPort
from mobe.core.edge.api.ports import RoutineWorkflowPort
from tests.support.application_port import (
    FakeRoutinePort,
    FakeRoutineWorkflowPort,
    FakeWorkflowPort,
)


def test_ports_are_runtime_checkable_and_satisfied_by_daemon_application(
    tmp_path: Path,
) -> None:
    app = DaemonApplication(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "daemon.sock",
        node_id="node-port-check",
        mobe_home=tmp_path,
        owner="owner",
        **daemon_dependencies(),
    )
    try:
        assert isinstance(app, RoutinePort)
        assert isinstance(app, WorkflowPort)
        assert isinstance(app, RoutineWorkflowPort)
    finally:
        app._close()
        app._close_home_lease()


def test_fake_port_bases_satisfy_ports_and_raise_named_not_implemented() -> None:
    routine = FakeRoutinePort()
    workflow = FakeWorkflowPort()
    combined = FakeRoutineWorkflowPort()

    assert isinstance(routine, RoutinePort)
    assert isinstance(workflow, WorkflowPort)
    assert isinstance(combined, RoutineWorkflowPort)

    routine_calls = (
        ("routine_add", lambda: routine.routine_add({})),
        ("routine_list", lambda: routine.routine_list({}, "user:owner")),
        ("routine_status", lambda: routine.routine_status({})),
        ("routine_audit", lambda: routine.routine_audit()),
        ("routine_remove", lambda: routine.routine_remove({})),
        ("routine_set", lambda: routine.routine_set({})),
        ("routine_pause", lambda: routine.routine_pause({})),
        ("routine_resume", lambda: routine.routine_resume({})),
        ("routine_actor_key", lambda: routine.routine_actor_key("user:owner")),
        ("routine_caller_is", lambda: routine.routine_caller_is("user:owner")),
        ("routines_bound_to", lambda: routine.routines_bound_to("agent:o:n:a")),
        ("routine_service_status", lambda: routine.routine_service_status("duty")),
        ("load_routine_text", lambda: routine.load_routine_text("version: 2")),
    )
    for name, call in routine_calls:
        with pytest.raises(NotImplementedError, match=f"^{name}$"):
            call()

    with pytest.raises(NotImplementedError, match="^workflow_caller$"):
        workflow.workflow_caller({})
