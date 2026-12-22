"""Actor-owned process custody authority."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from mobe.kernel import (
    ActorSpec,
    AdmissionResult,
    EffectCompleted,
    EffectRequest,
    ManagedHarnessProcess,
    terminate_fenced_process,
)

if TYPE_CHECKING:
    from mobe.kernel import EffectLane

from .diagnostics import freeze_rows
from .final_cleanup import cleanup_owned_processes
from .models import (
    ProcessCustodyCommand,
    ProcessCustodyCompleted,
    ProcessCustodyProjection,
)
from ..orphan_processes import (
    _DEFAULT_UNKNOWN_THRESHOLD_SECONDS,
    OrphanProcessRegistry,
    process_identities_comparable,
    process_identities_match,
)


class ProcessCustodyOverloaded(RuntimeError):
    pass


class _CustodyWaiter:
    def __init__(self) -> None:
        self.ready = threading.Event()
        self.result: ProcessCustodyCompleted | None = None
        self.error: BaseException | None = None


class OrphanProcessAuthority:
    """One ordered custody lane owns process references, probes and JSON state.

    The actor admits typed requests and publishes immutable projections.
    Its fixed effect lane is the only caller of the retained registry. Process
    objects stay in local custody under a short lock; commands carry only a
    token, PID and birth marker. Accepted work survives caller timeout.
    """

    def __init__(
        self,
        path: Path | None = None,
        *,
        identity_reader: Callable[[int], str | None],
        clock_ms: Callable[[], int] | None = None,
        unknown_threshold_seconds: float = _DEFAULT_UNKNOWN_THRESHOLD_SECONDS,
        logger: Callable[..., None] | None = None,
        capacity: int = 64,
        timeout: float = 10.0,
        actor_host=None,
    ) -> None:
        if actor_host is None:
            raise ValueError("orphan process custody requires an actor host")
        self._registry = OrphanProcessRegistry(
            path,
            identity_reader=identity_reader,
            clock_ms=clock_ms,
            unknown_threshold_seconds=unknown_threshold_seconds,
            logger=logger,
            cleanup_async=False,
        )
        self._guard = threading.Lock()
        self._generation = 1
        self._version = 0
        self._capacity = capacity
        self._timeout = timeout
        self._closed = False
        self._pending: dict[str, _CustodyWaiter] = {}
        self._processes: dict[str, ManagedHarnessProcess] = {}
        self._errors: dict[str, BaseException] = {}
        self._rejected = self._failed = 0
        self._rows = freeze_rows(self._registry.status())
        self._write_stats = self._registry.persistence_stats()
        self._cell = actor_host.spawn(
            ActorSpec(
                name="orphan-process-custody",
                handler_factory=lambda: self._receive,
                mailbox_capacity=capacity,
            )
        )
        self._effects: EffectLane[
            ProcessCustodyCommand, ProcessCustodyCompleted
        ] = actor_host.effect_lane(
            name="orphan-process-custody-io",
            execute=self._execute,
            complete=self._cell.tell,
            capacity=capacity,
        )

    def observe_start(
        self, harness_id: str, process: ManagedHarnessProcess, *,
        pid: int | None, marker: str | None,
    ) -> str:
        return self._call("start", harness_id, process, pid, marker).orphan_id or ""

    def observe_stop(
        self, harness_id: str, process: ManagedHarnessProcess, *,
        pid: int | None, marker: str | None,
    ) -> str:
        return self._call("stop", harness_id, process, pid, marker).orphan_id or ""

    def refresh_pid(
        self, harness_id: str, process: ManagedHarnessProcess, *,
        pid: int, marker: str | None,
    ) -> None:
        self._call("refresh-pid", harness_id, process, pid, marker)

    def refresh_active_pid(
        self, harness_id: str, process: ManagedHarnessProcess, *,
        pid: int, marker: str | None,
    ) -> None:
        self._call("refresh-active-pid", harness_id, process, pid, marker)

    def collect_once(self) -> int:
        return self._call("collect").retired

    def final_cleanup(self, timeout: float) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        empty_since: float | None = None
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0.02:
                return False
            try:
                result = self._call(
                    "final-cleanup", timeout=remaining - 0.02, wait_timeout=remaining
                )
            except TimeoutError:
                return False
            empty = result.retired == 1
            now = time.monotonic()
            if not empty:
                empty_since = None
            else:
                empty_since = now if empty_since is None else empty_since
                if now - empty_since >= 0.25:
                    return True
            time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))
        return False

    def retire_harness(self, harness_id: str) -> int:
        return self._call("retire-harness", harness_id).retired

    def status(self) -> tuple[dict[str, object], ...]:
        with self._guard:
            rows = self._rows
        return tuple(dict(row) for row in rows)

    def persistence_stats(self) -> dict[str, int]:
        with self._guard:
            return dict(self._write_stats)

    def projection(self) -> ProcessCustodyProjection:
        with self._guard:
            return ProcessCustodyProjection(
                self._generation, self._version, len(self._pending),
                self._rejected, self._failed, self._rows,
            )

    def _call(
        self, kind: str, harness_id: str = "",
        process: ManagedHarnessProcess | None = None,
        pid: int | None = None, marker: str | None = None,
        timeout: float | None = None, wait_timeout: float | None = None,
    ) -> ProcessCustodyCompleted:
        operation_id = uuid4().hex
        waiter = _CustodyWaiter()
        command = ProcessCustodyCommand(
            operation_id, self._generation, kind, harness_id, pid, marker, timeout
        )
        with self._guard:
            if self._closed or len(self._pending) >= self._capacity:
                self._rejected += 1
                raise ProcessCustodyOverloaded("process custody authority unavailable")
            self._pending[operation_id] = waiter
            if process is not None:
                self._processes[operation_id] = process
            admission = self._cell.tell(command)
            if admission is not AdmissionResult.ACCEPTED:
                self._pending.pop(operation_id)
                self._processes.pop(operation_id, None)
                self._rejected += 1
                raise ProcessCustodyOverloaded(
                    f"process custody admission: {admission.value}"
                )
        wait_budget = self._timeout if wait_timeout is None else max(0.0, wait_timeout)
        if not waiter.ready.wait(wait_budget):
            raise TimeoutError(
                f"process custody {operation_id} accepted but still pending"
            )
        if waiter.error is not None:
            raise waiter.error
        assert waiter.result is not None
        return waiter.result

    def _receive(self, command: object) -> None:
        if isinstance(command, ProcessCustodyCommand):
            admission = self._effects.submit(
                EffectRequest(command.operation_id, command.generation, command)
            )
            if admission is not AdmissionResult.ACCEPTED:
                with self._guard:
                    self._errors[command.operation_id] = ProcessCustodyOverloaded(
                        "process custody I/O lane full"
                    )
                self._settle(ProcessCustodyCompleted(
                    command.operation_id, command.generation,
                    None, 0, self._rows, "ProcessCustodyOverloaded",
                ))
            return
        if isinstance(command, EffectCompleted):
            if command.generation == self._generation:
                result = command.result or ProcessCustodyCompleted(
                    command.operation_id, command.generation,
                    None, 0, self._rows, command.error or "ProcessCustodyEffectError",
                )
                self._settle(result)
            self._effects.acknowledge(command.operation_id, command.generation)
            return
        raise TypeError("unsupported process custody command")

    def _settle(self, result: ProcessCustodyCompleted) -> None:
        with self._guard:
            waiter = self._pending.pop(result.operation_id, None)
            if waiter is None:
                return
            self._processes.pop(result.operation_id, None)
            error = self._errors.pop(result.operation_id, None)
            if error is not None or result.error is not None:
                self._failed += 1
            else:
                self._rows = result.rows
                self._version += 1
            waiter.result = result
            waiter.error = error
            waiter.ready.set()

    def _execute(self, command: ProcessCustodyCommand) -> ProcessCustodyCompleted:
        """Execute one custody command on the ordered effect lane.

        ProcessCustodyCommand carries harness_id and the registry signature is
        ``(harness_id, process, *, pid, marker)``. Passing that field through
        avoids the launch failure on the authority lane caught by #1370's first
        verdict.
        """
        orphan_id = None
        try:
            if command.kind in {"start", "stop"}:
                with self._guard:
                    process = self._processes[command.operation_id]
                operation = (
                    self._registry.observe_start
                    if command.kind == "start" else self._registry.observe_stop
                )
                orphan_id = operation(
                    command.harness_id, process,
                    pid=command.pid, marker=command.marker,
                )
                retired = 0
            elif command.kind in {"refresh-pid", "refresh-active-pid"}:
                with self._guard:
                    process = self._processes.get(command.operation_id)
                if process is not None and command.pid is not None:
                    refresh = (
                        self._registry.refresh_active_pid
                        if command.kind == "refresh-active-pid"
                        else self._registry.refresh_pid
                    )
                    refresh(
                        command.harness_id,
                        process,
                        pid=command.pid,
                        marker=command.marker,
                    )
                    with self._guard:
                        self._processes.pop(command.operation_id, None)
                retired = 0
            elif command.kind == "final-cleanup":
                retired = int(cleanup_owned_processes(
                    self._registry, command.timeout if command.timeout is not None else self._timeout,
                    identities_match=process_identities_match,
                    identities_comparable=process_identities_comparable,
                    terminate=terminate_fenced_process))
            elif command.kind == "collect":
                retired = self._registry.collect_once()
            elif command.kind == "retire-harness":
                retired = self._registry.retire_harness(command.harness_id)
            else:
                raise TypeError("unsupported custody effect")
            return ProcessCustodyCompleted(
                command.operation_id, command.generation, orphan_id, retired,
                freeze_rows(self._registry.status()),
            )
        except BaseException as error:
            with self._guard:
                self._errors[command.operation_id] = error
            return ProcessCustodyCompleted(
                command.operation_id, command.generation,
                None, 0, freeze_rows(self._registry.status()),
                type(error).__name__,
            )

        finally:
            stats = self._registry.persistence_stats()
            with self._guard:
                self._write_stats = stats

    def close(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._guard:
            self._closed = True
        while True:
            with self._guard:
                pending = bool(self._pending)
            if not pending:
                break
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)
        if not self._effects.close(max(0.0, deadline - time.monotonic())):
            return False
        return self._cell.stop(max(0.0, deadline - time.monotonic()))
