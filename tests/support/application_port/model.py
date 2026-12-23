"""Typed fake base class for edge.api ModelConfigurationPort tests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class FakeModelConfigurationPort:
    """Model port double whose unimplemented operation fails with its member name."""

    def dispatch_model_action(self, action: str, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("dispatch_model_action")
