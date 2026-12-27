"""A real lifecycle coordinator over a real harness actor, with recorded facts.

Real: LifecycleCoordinator, CorrelationEventRouter, HarnessLifecycleDomainPort,
HarnessPortClient, HarnessRuntimeActor and the desired-state store.  Stand-ins:
the launched program, and the agent and route domains (``_CompletionPorts``).
The composition differs from the daemon in one point that matters here: the
journal is a plain store, so a write does not queue behind the state writer.

Nothing changes how versions are compared.  Both sides read the version
through the callable given to the port, exactly as the daemon wires it, and
that callable only writes down who read which value.  A test may
* run ordinary actor commands just before the journal write that sits between
  the two reads (``in_window``), or
* make every journal access slower (``store_delay``) while another thread
  sends ordinary commands (``traffic``).

Time is scaled 1:10.  The proportions of the product are kept: completion wait
2 s to operation deadline 70 s is 1:35, here 0.2 s to 7 s.
"""

from __future__ import annotations

import inspect
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.composition import CorrelatedDomainEvents, HarnessPortClient
from mobe.core.app.correlation.correlation import (
    CompletionReceipt,
    CorrelationEventRouter,
)
from mobe.core.app.lifecycle.atomic_lifecycle_ports import HarnessLifecycleDomainPort
from mobe.core.app.lifecycle.lifecycle_coordinator import LifecycleCoordinator
from mobe.core.app.lifecycle_manager import (
    LifecycleOperation,
    LifecyclePorts,
    LifecycleResult,
    LifecycleState,
    _LifecycleStore,
)
from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.harness.actor.actor import HarnessRuntimeActor
from mobe.kernel import LIFECYCLE_OPERATION_DEADLINE_SECONDS, LifecycleMutationCompleted
from mobe.kernel.impl.contracts.ports import PortAdmission

from ..support import TERMINAL_WAIT_SECONDS, _CompletionPorts, _settles

TIME_SCALE = 10.0
PRODUCT_COMPLETION_TIMEOUT = (
    inspect.signature(LifecycleCoordinator.__init__).parameters["completion_timeout"].default
)
COMPLETION_TIMEOUT = PRODUCT_COMPLETION_TIMEOUT / TIME_SCALE
OPERATION_DEADLINE = LIFECYCLE_OPERATION_DEADLINE_SECONDS / TIME_SCALE
HARNESS_STEP = "harness.ensure"
HARNESS_ORDINAL = 3


@dataclass
class _Program:
    running: bool = True
    pid: int | None = None

    def stop(self) -> None:
        self.running = False


class _Launcher:
    """Starts the stand-in program after ``seconds`` and once ``gate`` is open."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self.gate = threading.Event()
        self.gate.set()
        self.starts = 0

    def start(self, _spec: object) -> _Program:
        self.starts += 1
        time.sleep(self.seconds)
        self.gate.wait(TERMINAL_WAIT_SECONDS)
        return _Program()


@dataclass(frozen=True)
class Published:
    at: float
    event: object
    attempt_token: str
    receipt: CompletionReceipt


class _RecordingRouter(CorrelationEventRouter):
    def __init__(self) -> None:
        super().__init__()
        self.published: list[Published] = []

    def publish(self, event, *, attempt_token=None, **options):  # type: ignore[no-untyped-def]
        at = time.monotonic()
        receipt = super().publish(event, attempt_token=attempt_token, **options)
        if attempt_token is not None:
            self.published.append(Published(at, event, attempt_token, receipt))
        return receipt


class _SlowDatabase:
    """The journal's database; every open costs ``delay`` more."""

    def __init__(self, database: object, delay: float) -> None:
        self._database = database
        self._delay = delay

    def __getattr__(self, name: str) -> object:
        return getattr(self._database, name)

    @contextmanager
    def read(self) -> Iterator[object]:
        time.sleep(self._delay)
        with self._database.read() as db:  # type: ignore[attr-defined]
            yield db

    @contextmanager
    def transaction(self, *args: object, **kwargs: object) -> Iterator[object]:
        time.sleep(self._delay)
        with self._database.transaction(*args, **kwargs) as db:  # type: ignore[attr-defined]
            yield db


class _Journal(_LifecycleStore):
    """The real journal; ``in_window`` runs before the write between the reads."""

    in_window: Callable[[], None] | None = None

    def mark_dispatched(self, operation_id: str, name: str, direction: str) -> None:
        if self.in_window is not None and (name, direction) == (HARNESS_STEP, "forward"):
            self.in_window()
        super().mark_dispatched(operation_id, name, direction)


@dataclass(frozen=True)
class VersionRead:
    at: float
    by_port: bool
    version: int


@dataclass(frozen=True)
class Facts:
    state: LifecycleState
    error: str | None
    elapsed: float
    starts: int
    done_after: float | None
    tries: int
    tries_after_done: int
    windows: tuple[tuple[int, float], ...]
    dropped: int
    committed: int
    messages_per_second: float

    def __str__(self) -> str:
        moved = [count for count, _ in self.windows]
        longest = max((seconds for _, seconds in self.windows), default=0.0)
        done = "never" if self.done_after is None else f"{self.done_after:.2f}s"
        return (
            f"state={self.state.value} after={self.elapsed:.2f}s "
            f"deadline={OPERATION_DEADLINE:g}s starts={self.starts} work_done={done} "
            f"tries={self.tries} tries_after_done={self.tries_after_done} "
            f"dropped={self.dropped} committed={self.committed} "
            f"moved_in_window={moved} longest_window={longest * 1000:.0f}ms "
            f"actor_messages_per_s={self.messages_per_second:.0f} error={self.error}"
        )


class Rig:
    def __init__(
        self, tmp_path: Path, actor_host: object, *, launch_seconds: float, store_delay: float
    ) -> None:
        self.reads: list[VersionRead] = []
        self.launcher = _Launcher(launch_seconds)
        self.events = CorrelatedDomainEvents()
        desired = DesiredStateStore(tmp_path / "desired.json")
        self.actor = HarnessRuntimeActor(
            self.launcher,  # type: ignore[arg-type]
            event_sink=self.events,
            desired_state=desired,
            actor_host_fallback=standalone_actor_host_registry,
            desired_state_io_factory=DesiredStateIoPort,
            orphan_processes_factory=OrphanProcessAuthority,
            process_owner_factory=own_process,
        )
        self.client = HarnessPortClient(self.actor, self.events)
        self.router = _RecordingRouter()
        self.harness_port = HarnessLifecycleDomainPort(
            failure_control=self.client.fail_lifecycle,
            domain="harness",
            router=self.router,
            generation=lambda: self.client.generation,
            version=self._read_version,
            submit_domain=self.client.submit_lifecycle,
            wait_domain=self.client.wait_lifecycle,
            retire_receipt=self.client.retire_lifecycle_receipt,
            confirm_receipt_retired=self.client.confirm_lifecycle_receipt_retired,
            release_replay_claim=self.actor.release_lifecycle_replay,
        )
        others = _CompletionPorts(self.router)
        self.journal = _Journal(_SlowDatabase(desired.state_db, store_delay))  # type: ignore[arg-type]
        self.coordinator = LifecycleCoordinator(
            desired.state_db,
            LifecyclePorts(others, self.harness_port, others),
            self.router,
            journal_store=self.journal,
            completion_timeout=COMPLETION_TIMEOUT,
            operation_deadline=OPERATION_DEADLINE,
            actor_host=actor_host,
        )

    def _read_version(self) -> int:
        version = self.client.version
        by_port = threading.current_thread().name == "mobe-harness-lifecycle-port"
        self.reads.append(VersionRead(time.monotonic(), by_port, version))
        return version

    def maintenance_pass(self) -> None:
        """Three of the commands that every daemon runtime pass sends the actor."""

        self.client.reconcile()
        self.client.drain_failure_notices()
        self.client.drain_readiness_reports()

    @contextmanager
    def traffic(self, gap: float | None) -> Iterator[None]:
        """Send one ordinary command, wait ``gap``, and repeat."""

        stop = threading.Event()

        def send() -> None:
            while not stop.wait(gap):
                self.client.drain_readiness_reports()

        sender = threading.Thread(target=send, name="ordinary-traffic", daemon=True)
        if gap is not None:
            sender.start()
        try:
            yield
        finally:
            stop.set()
            if gap is not None:
                sender.join(5.0)

    def submit(self, operation: LifecycleOperation) -> None:
        assert self.coordinator.submit(operation) is PortAdmission.ACCEPTED

    def wait(self, operation_id: str) -> LifecycleResult:
        return self.coordinator.wait(operation_id, TERMINAL_WAIT_SECONDS)

    def completions(self, attempt_token: str) -> list[Published]:
        return [
            item
            for item in tuple(self.router.published)
            if item.attempt_token == attempt_token
            and isinstance(item.event, LifecycleMutationCompleted)
        ]

    def run(self, operation: LifecycleOperation, *, gap: float | None = None) -> Facts:
        """Start one Agent; the facts end where the forward half ends."""

        operation_id = operation.operation_id
        first_read = len(self.reads)
        first_version = self.client.version
        began = time.monotonic()
        with self.traffic(gap):
            self.submit(operation)
            assert _settles(
                lambda: self.coordinator.result(operation_id).state is not LifecycleState.RUNNING,
                timeout=OPERATION_DEADLINE * 3,
                step=0.05,
            ), "the operation neither finished nor reached its deadline"
            ended = time.monotonic()
            last_version = self.client.version
            reads = [item for item in self.reads[first_read:] if item.at <= ended]
        result = self.wait(operation_id)
        published = self.completions(f"{operation_id}:forward:{HARNESS_ORDINAL}")
        done = published[0].at if published else None
        tries = [item for item in reads if not item.by_port]
        return Facts(
            state=result.state,
            error=result.error,
            elapsed=ended - began,
            starts=self.launcher.starts,
            done_after=None if done is None else done - began,
            tries=len(tries),
            tries_after_done=0 if done is None else sum(item.at > done for item in tries),
            windows=tuple(_windows(reads)),
            dropped=sum(item.receipt is CompletionReceipt.STALE for item in published),
            committed=sum(item.receipt is CompletionReceipt.COMMITTED for item in published),
            messages_per_second=(last_version - first_version) / (ended - began),
        )

    def close(self) -> None:
        self.launcher.gate.set()
        self.journal.in_window = None
        self.coordinator.drain(5.0)
        self.harness_port.drain(5.0)
        self.actor.close_runtime(TERMINAL_WAIT_SECONDS)
        self.events.close()


def _windows(reads: list[VersionRead]) -> Iterator[tuple[int, float]]:
    """Messages handled, and time passed, between the two reads of each try."""

    asked: VersionRead | None = None
    for item in reads:
        if not item.by_port:
            asked = item
        elif asked is not None:
            yield item.version - asked.version, item.at - asked.at


__all__ = [
    "COMPLETION_TIMEOUT",
    "HARNESS_ORDINAL",
    "OPERATION_DEADLINE",
    "Facts",
    "Rig",
]
