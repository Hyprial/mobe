"""Typed fake base class for worker relay port tests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class FakeWorkerRelayPort:
    def dispatch_worker_relay(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("dispatch_worker_relay")
