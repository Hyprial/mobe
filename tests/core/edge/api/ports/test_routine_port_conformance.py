"""Runtime conformance tests for edge.api routine and workflow ports."""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.kernel import DaemonRequestError, ipc_errors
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


def _app(tmp_path: Path) -> DaemonApplication:
    return DaemonApplication(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "daemon.sock",
        node_id="node-port-status",
        mobe_home=tmp_path,
        owner="owner",
        **daemon_dependencies(),
    )


class _RecordingService:
    def __init__(self) -> None:
        self.names: list[str] = []

    def status(self, *, name: str) -> dict[str, object]:
        self.names.append(name)
        return {"name": name, "owner": "user:owner"}


@pytest.mark.parametrize("name", [None, "", 3])
def test_routine_service_status_without_a_service_returns_none_before_validating(
    tmp_path: Path, name: object
) -> None:
    app = _app(tmp_path)
    original = app._routine_service
    try:
        app._routine_service = None
        assert app.routine_service_status(name) is None
    finally:
        app._routine_service = original
        app._close()
        app._close_home_lease()


@pytest.mark.parametrize("name", [None, "", 3])
def test_routine_service_status_rejects_an_invalid_name_before_calling_status(
    tmp_path: Path, name: object
) -> None:
    app = _app(tmp_path)
    original = app._routine_service
    service = _RecordingService()
    try:
        app._routine_service = service
        with pytest.raises(DaemonRequestError) as raised:
            app.routine_service_status(name)
        assert raised.value.code == ipc_errors.INVALID_ARGUMENT
        assert str(raised.value) == "name must be a non-empty string"
        assert service.names == []
    finally:
        app._routine_service = original
        app._close()
        app._close_home_lease()


def test_routine_service_status_returns_the_service_status(tmp_path: Path) -> None:
    app = _app(tmp_path)
    original = app._routine_service
    service = _RecordingService()
    try:
        app._routine_service = service
        assert app.routine_service_status("duty") == {"name": "duty", "owner": "user:owner"}
        assert service.names == ["duty"]
    finally:
        app._routine_service = original
        app._close()
        app._close_home_lease()


def test_load_routine_text_passes_the_text_and_label_to_the_loader(tmp_path: Path) -> None:
    app = _app(tmp_path)
    original = app._routine_text_loader
    calls: list[tuple[str, str]] = []
    try:
        app._routine_text_loader = lambda text, *, label: calls.append((text, label)) or "spec"
        assert app.load_routine_text("version: 2", label="plan") == "spec"
        assert app.load_routine_text("version: 2") == "spec"
        assert calls == [("version: 2", "plan"), ("version: 2", "routine")]
    finally:
        app._routine_text_loader = original
        app._close()
        app._close_home_lease()
