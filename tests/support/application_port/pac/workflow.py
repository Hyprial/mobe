"""Typed fake base class for edge.api WorkflowPort tests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class FakeWorkflowPort:
    """Typed test double base implementing WorkflowPort with NotImplementedError defaults."""

    def workflow_caller(self, params: Mapping[str, Any]) -> str:
        raise NotImplementedError("workflow_caller")


__all__ = ["FakeWorkflowPort"]
