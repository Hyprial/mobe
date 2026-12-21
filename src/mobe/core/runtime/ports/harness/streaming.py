# Decision record (core boundary slice 3, 2026-12-20, #1334):
# - Pure streaming turn vocabulary, steer error types, RunFacts,
#   BaseTurnProcess/ConcurrentTurnProcess markers, PROCESS_FORCE_JOIN_SECONDS,
#   and the DeliveryEnqueueGate Protocol moved into core/runtime/ports/harness
#   so harness adapters import them via the runtime.ports public face.
"""Streaming-turn protocol vocabulary, turn-process family roots, and gates."""

from __future__ import annotations

import math
import os
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Protocol, Self

from mobe.kernel import AdmissionResult

from ..agent_runtime import AgentRuntimeContext
from ..process import HarnessDelivery, HarnessResult

__all__ = [
    "PROCESS_FORCE_JOIN_SECONDS",
    "TURN_IDLE_TIMEOUT_ENV",
    "TURN_TIMEOUT_ENV",
    "BaseRunState",
    "BaseTurnProcess",
    "ConcurrentTurnProcess",
    "DeliveryEnqueueGate",
    "ObservationHealth",
    "ProgressObservation",
    "RunCertainty",
    "RunFacts",
    "RunScope",
    "RunState",
    "SteerRejected",
    "SteerUnknown",
    "TurnClient",
    "TurnClientFactory",
    "TurnCompletedObserver",
    "TurnFailureSpecObserver",
    "TurnStartedObserver",
    "resolve_turn_timeout_seconds",
]

PROCESS_FORCE_JOIN_SECONDS = 1.0
TURN_TIMEOUT_ENV = "MOBE_TURN_TIMEOUT_SECONDS"
TURN_IDLE_TIMEOUT_ENV = "MOBE_TURN_IDLE_TIMEOUT_SECONDS"

BaseRunState = Literal["unknown", "starting", "idle", "in-turn", "stopping", "not-running"]
RunState = Literal[BaseRunState, "blocked", "suspected-stuck"]
RunCertainty = Literal["observed", "inferred", "unknown"]
RunScope = Literal["whole-session", "carrier-deliveries"]
ObservationHealth = Literal["current", "stale", "unavailable", "partial", "resync-required"]


@dataclass(frozen=True, slots=True)
class RunFacts:
    """Data-only, ephemeral evidence from an existing serialized owner."""

    source_epoch: str = "unavailable"
    known: bool = False
    running: bool = False
    contact_current: bool = True
    contact_left_ms: int | None = field(default=None, compare=False, kw_only=True)
    contact_source: str | None = field(default=None, compare=False, kw_only=True)
    conflict: bool = False
    resync_required: bool = False
    scope: RunScope = "whole-session"
    open_count: int = 0
    since_ms: int | None = None
    since_monotonic_ms: int | None = None
    exit_verified: bool = False
    process_exit_supported: bool = False
    operation: Literal["starting", "stopping"] | None = None
    provider_block: bool = False
    permission_supported: bool = False
    waits: tuple[tuple[str, int | None], ...] = ()
    activity_supported: bool = False
    quiet: bool = False
    quiet_after_ms: int | None = None
    last_activity_at_ms: int | None = None
    terminal_observed: bool = False
    terminal_status: str | None = None
    terminal_status_kind: str | None = None
    terminal_status_since_ms: int | None = None


class BaseTurnProcess:
    """Common process-family marker for shared turn lifecycle implementations."""

    def active_delivery_ids(self) -> tuple[str, ...]:
        """Read the turn being executed, excluding queued work and completed results."""

        runtime = getattr(self, "_turn_runtime", None)
        item = runtime.read_in_flight() if runtime is not None else None
        if item is None or item.notice:
            return ()
        return item.message_ids or (item.delivery_id,)

    def read_run_facts(self) -> RunFacts:
        """Read the concrete turn owner; marker membership alone grants no coverage."""

        runtime = getattr(self, "_turn_runtime", None)
        if runtime is None:
            return RunFacts()
        facts = runtime.read_run_facts()
        ready = self._ready.is_set() and not self._stopping.is_set()
        with self._lock:
            client = self._client
        read_activity = getattr(client, "read_run_activity", None)
        activity = read_activity() if callable(read_activity) else None
        return replace(
            facts,
            running=ready and self.running,
            activity_supported=activity is not None,
            quiet=activity[0] if activity is not None else False,
            quiet_after_ms=activity[2] if activity is not None else None,
            last_activity_at_ms=activity[1] if activity is not None else None,
        )

    @property
    def dispatch_ready(self) -> bool:
        """Whether dispatch may hand this process a turn without blocking."""

        wait_ready = getattr(self, "wait_ready", None)
        if callable(wait_ready):
            return bool(wait_ready(timeout=0))
        return bool(getattr(self, "running", False))


class ConcurrentTurnProcess(BaseTurnProcess):
    """Bounded concurrent turn-process family seam."""

    def __init__(self, *, concurrency: int) -> None:
        if concurrency < 1:
            raise ValueError("concurrent turn-process capacity must be positive")
        self.concurrency = concurrency


class SteerRejected(RuntimeError):
    """A client proved the native adapter did NOT accept the steer input."""


class SteerUnknown(RuntimeError):
    """The native write may have landed; acceptance is unprovable."""


class TurnFailureSpecObserver(Protocol):
    """Observer seam for turn failures with the worker's spec context attached."""

    def __call__(
        self,
        failure: str,
        *,
        harness: str,
        provider: str | None,
        model: str | None,
        worker: str,
        runtime_context: AgentRuntimeContext | None = None,
    ) -> AdmissionResult | None: ...


class TurnCompletedObserver(Protocol):
    """Never-raises observer for a terminal headless turn."""

    def __call__(
        self,
        delivery: HarnessDelivery,
        result: HarnessResult,
        *,
        started_at_ms: int,
        ended_at_ms: int,
        tool_names: tuple[str, ...],
        turn_id: str,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class ProgressObservation:
    """A harness-side progress signal before the pump stamps delivery context."""

    phase: str
    summary: str
    tool_call_id: str | None = None
    tool_name: str | None = None
    detail: dict[str, Any] | None = None
    terminal: bool = False


class TurnClient(Protocol):
    """One harness conversation that turns a prompt into a terminal result."""

    async def __aenter__(self) -> Self: ...

    async def __aexit__(self, *args: object) -> bool | None: ...

    async def query(self, prompt: str) -> None: ...

    def receive_response(self) -> AsyncIterator[object]: ...

    async def interrupt(self) -> None: ...


TurnClientFactory = Callable[[], TurnClient]


class TurnStartedObserver(Protocol):
    """Observer seam fired when a headless turn begins."""

    def __call__(self, delivery: HarnessDelivery, client: TurnClient, *, turn_id: str) -> None: ...


class DeliveryEnqueueGate(Protocol):
    """Pre-enqueue PAC/inbox currency check injected by the composition root.

    Returns ``("admit", None)`` to enqueue normally, ``("defer", None)`` to
    reject the enqueue without terminalizing, ``("withdrawn", failure_code)``
    to record an immediate terminal interrupted result without skip logging,
    or ``("skipped", failure_code)`` to interrupt and log ``worker.turn.skipped``.
    """

    def __call__(
        self,
        state_dir: Path,
        delivery: HarnessDelivery,
        *,
        warn: Callable[[str, str], None],
    ) -> tuple[Literal["admit", "defer", "withdrawn", "skipped"], str | None]: ...


def resolve_turn_timeout_seconds(
    configured: float | None,
    *,
    default: float,
    env_var: str = TURN_TIMEOUT_ENV,
) -> float:
    """Timeout precedence: launch spec, then environment, then default."""

    if configured is not None:
        if configured < 0:
            raise ValueError("turn timeout must not be negative (0 disables)")
        return math.inf if configured == 0 else configured
    raw = os.environ.get(env_var)
    if raw is None or not raw.strip():
        return math.inf if default == 0 else default
    try:
        parsed = float(raw)
    except ValueError as error:
        raise ValueError(f"{env_var} must be a number, got {raw!r}") from error
    if parsed < 0:
        raise ValueError(
            f"{env_var} must not be negative (0 disables), got {raw!r}"
        )
    return math.inf if parsed == 0 else parsed
