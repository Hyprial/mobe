"""Typed fake base class for edge.api WorkflowPort tests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class FakeWorkflowPort:
    """Typed test double base implementing WorkflowPort with NotImplementedError defaults."""

    def workflow_caller(self, params: Mapping[str, Any]) -> str:
        raise NotImplementedError("workflow_caller")

    @property
    def workflow_ready(self) -> bool:
        raise NotImplementedError("workflow_ready")

    def workflow_runs(self, *, limit: int, viewer: str | None) -> dict[str, Any]:
        raise NotImplementedError("workflow_runs")

    def dispatch_matrix_resolve(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("dispatch_matrix_resolve")

    def workflow_remote_current(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("workflow_remote_current")

    def workflow_worker_control(self, method: str, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("workflow_worker_control")

    def workflow_start(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("workflow_start")

    def workflow_plan(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("workflow_plan")

    def workflow_expansion_plan(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("workflow_expansion_plan")

    def workflow_complete_or_fail(self, method: str, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("workflow_complete_or_fail")

    def workflow_status_group(self, method: str, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("workflow_status_group")


__all__ = ["FakeWorkflowPort"]
