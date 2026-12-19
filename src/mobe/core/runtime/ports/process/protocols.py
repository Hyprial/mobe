"""Harness-neutral process Protocols and kernel process re-exports."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from mobe.kernel import (
    HarnessLaunchSpec,
    ManagedHarnessProcess as ManagedHarnessProcess,
    ProcessLiveness as ProcessLiveness,
    ProcessLivenessProbeError as ProcessLivenessProbeError,
)

from .delivery import HarnessDelivery
from .result import HarnessResult


@runtime_checkable
class StreamingHarnessProcess(Protocol):
    """Optional injection seam implemented by managed streaming runtimes."""

    @property
    def running(self) -> bool: ...

    @property
    def pid(self) -> int | None: ...

    def stop(self) -> None: ...

    def enqueue(self, delivery: HarnessDelivery) -> bool: ...

    def drain_results(self, limit: int | None = None) -> tuple[HarnessResult, ...]: ...

    def interrupt(self, delivery_id: str, *, timeout: float = 1.0) -> bool: ...


@runtime_checkable
class DaemonInterruptibleHarnessProcess(Protocol):
    """Optional seam for recording a daemon-owned turn stop before I/O."""

    def prepare_daemon_interruption(self, reason: str) -> None: ...


@runtime_checkable
class HarnessLauncher(Protocol):
    """Placeholder seam used while harness implementations land independently."""

    def start(self, spec: HarnessLaunchSpec) -> ManagedHarnessProcess: ...


__all__ = [
    "DaemonInterruptibleHarnessProcess",
    "HarnessLauncher",
    "ManagedHarnessProcess",
    "ProcessLiveness",
    "ProcessLivenessProbeError",
    "StreamingHarnessProcess",
]
