"""Bounded asynchronous access to the shared desired-state authority.

Business actors submit immutable operation values here instead of waiting on
StatePersistence from their mailbox thread.  One worker preserves mutation
ordering.  EffectLane retains every completion until the owning actor handles
and acknowledges it, including across actor generation replacement.

S9 layer F3 (2026-12-09) removed the interactive session operations; they
were the only ones that carried the caller's cost origin into the store, so
the origin now only labels this lane's own cost rows.
"""

from __future__ import annotations

import time
import threading
from typing import TYPE_CHECKING, Callable

from mobe.kernel import AdmissionResult
from mobe.kernel import EffectCompleted, EffectRequest
from mobe.kernel import CallCostCounters

if TYPE_CHECKING:
    from mobe.kernel import EffectLane

from mobe.core.runtime.agent.desired_state import DesiredState
from mobe.core.runtime.agent.interface import (
    DesiredStateIoCompleted,
    DesiredStateIoRequest,
    DesiredStateOperation,
    StateCostOrigin,
)
from mobe.core.app.state_persistence import (
    StateCommandCompleted,
    StatePersistenceTimeout,
)


_IO_COST_KEYS = frozenset(
    f"{operation.value}/{origin.value}"
    for operation in DesiredStateOperation
    for origin in StateCostOrigin
)


class DesiredStateIoPort:
    """One ordered, bounded desired-state effect lane."""

    def __init__(
        self,
        store: object,
        *,
        complete: Callable[[EffectCompleted[DesiredStateIoCompleted]], AdmissionResult],
        late_result: Callable[[str], StateCommandCompleted | None] | None = None,
        capacity: int = 128,
        retry_seconds: float = 0.01,
        actor_host=None,
    ) -> None:
        if actor_host is None:
            raise ValueError("desired-state I/O requires an actor host")
        self._store = store
        self._late_result = late_result
        self._complete = complete
        self._command_costs = CallCostCounters(_IO_COST_KEYS, wall=False)
        self._handoff_lock = threading.Lock()
        self._delivered: set[tuple[str, int]] = set()
        self._effects: EffectLane[DesiredStateIoRequest, DesiredStateIoCompleted] = (
            actor_host.effect_lane(
                name="desired-state-io",
                execute=self._execute,
                complete=self._deliver,
                capacity=capacity,
                workers=1,
                retry_seconds=retry_seconds,
            )
        )

    def submit(self, request: DesiredStateIoRequest) -> AdmissionResult:
        return self._effects.submit(
            EffectRequest(request.operation_id, request.owner_generation, request)
        )

    def acknowledge(self, request: DesiredStateIoRequest) -> bool:
        acknowledged = self._effects.acknowledge(
            request.operation_id, request.owner_generation
        )
        with self._handoff_lock:
            self._delivered.discard(
                (request.operation_id, request.owner_generation)
            )
        return acknowledged

    def redeliver(self, request: DesiredStateIoRequest) -> None:
        """Release one accepted mailbox handoff without releasing effect custody."""

        with self._handoff_lock:
            self._delivered.discard(
                (request.operation_id, request.owner_generation)
            )

    def close(self, timeout: float) -> bool:
        return self._effects.close(timeout)

    @property
    def command_costs(self) -> CallCostCounters:
        return self._command_costs

    def _deliver(
        self, event: EffectCompleted[DesiredStateIoCompleted]
    ) -> AdmissionResult:
        token = (event.operation_id, event.generation)
        with self._handoff_lock:
            if token in self._delivered:
                return AdmissionResult.ACCEPTED
            # Reserve before tell: a fast actor may acknowledge before the
            # admission call returns.
            self._delivered.add(token)
        try:
            admission = self._complete(event)
        except BaseException:
            with self._handoff_lock:
                self._delivered.discard(token)
            raise
        if admission is not AdmissionResult.ACCEPTED:
            with self._handoff_lock:
                self._delivered.discard(token)
        return admission

    def _execute(self, request: DesiredStateIoRequest) -> DesiredStateIoCompleted:
        costs = self._command_costs
        started_cpu = time.thread_time() if costs.enabled else 0.0
        completion = self._execute_owned(request)
        if costs.enabled:
            costs.record(
                f"{request.operation.value}/{request.cost_origin.value}",
                cpu_seconds=time.thread_time() - started_cpu,
                error=completion.error_code is not None,
            )
        return completion

    def _execute_owned(
        self, request: DesiredStateIoRequest
    ) -> DesiredStateIoCompleted:
        try:
            method = getattr(self._store, request.operation.value)
            try:
                args = request.args
                if request.operation is DesiredStateOperation.SYNC_HARNESS_SESSION_REFS:
                    args = (dict(args[0]),)
                result = method(*args, **dict(request.kwargs))
            except StatePersistenceTimeout as error:
                result = self._join_late(error.correlation_id)
            snapshot = self._store.load()
            return DesiredStateIoCompleted(request, result, snapshot)
        except BaseException as error:
            # Exceptions and tracebacks are mutable thread-affine objects.
            # Completion messages carry only stable typed text.
            try:
                snapshot = self._store.load()
            except BaseException:
                snapshot = DesiredState()
            return DesiredStateIoCompleted(
                request,
                None,
                snapshot,
                type(error).__name__,
                str(error),
                isinstance(error, OSError),
                error.errno if isinstance(error, OSError) else None,
                error.strerror if isinstance(error, OSError) else None,
                error.filename if isinstance(error, OSError) else None,
                error.filename2 if isinstance(error, OSError) else None,
            )

    def _join_late(self, correlation_id: str) -> object:
        if self._late_result is None:
            raise StatePersistenceTimeout(correlation_id)
        while True:
            completion = self._late_result(correlation_id)
            if completion is None:
                time.sleep(0.01)
                continue
            if completion.error is not None:
                raise completion.error
            return completion.result
