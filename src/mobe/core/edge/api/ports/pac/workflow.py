"""Consumer-owned application port for workflow-domain operations.

Expanded in #1357 slice 8 (#1414): the ``workflow.*`` and
``dispatch.matrix.resolve`` handlers call these members instead of the private
producers of ``_WorkflowSurfaceMixin``.  ``workflow_ready`` and
``workflow_runs`` replace reading the application's workflow service object.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class WorkflowPort(Protocol):
    """Typed application surface consumed by workflow-domain edge handlers."""

    def workflow_caller(self, params: Mapping[str, Any]) -> str: ...

    @property
    def workflow_ready(self) -> bool: ...

    def workflow_runs(self, *, limit: int, viewer: str | None) -> dict[str, Any]: ...

    def dispatch_matrix_resolve(self, params: Mapping[str, Any]) -> Any: ...

    def workflow_remote_current(self, params: Mapping[str, Any]) -> Any: ...

    def workflow_worker_control(self, method: str, params: Mapping[str, Any]) -> Any: ...

    def workflow_start(self, params: Mapping[str, Any]) -> Any: ...

    def workflow_plan(self, params: Mapping[str, Any]) -> Any: ...

    def workflow_expansion_plan(self, params: Mapping[str, Any]) -> Any: ...

    def workflow_complete_or_fail(self, method: str, params: Mapping[str, Any]) -> Any: ...

    def workflow_status_group(self, method: str, params: Mapping[str, Any]) -> Any: ...


__all__ = ["WorkflowPort"]
