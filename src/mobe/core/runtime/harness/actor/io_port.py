"""Process I/O port for the harness actor.

Potentially blocking launcher/process operations are handed to this port and
reported back as generation-fenced completions; the actor remains the only
writer of lifecycle state.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from dataclasses import replace as with_changes
from functools import partial
from pathlib import Path
from typing import cast
from mobe.kernel import AdmissionResult
from mobe.core.runtime.ports import (
    DaemonInterruptibleHarnessProcess,
    HarnessLauncher,
    OrphanProcessFactory,
    OrphanProcessPort,
    OwnedHarnessProcess,
    ProcessFactsObserved,
    ProcessOwnerFactory,
)
from mobe.kernel  import (
    ManagedHarnessProcess,
)
from mobe.kernel import (
    HarnessLaunchSpec,
    managed_harness_args_supported,
    validate_harness_launch_args,
)
from mobe.core.runtime.harness.runtime.ports  import (
    HarnessCallIoCompleted,
    HarnessProcessStarted,
    HarnessStopIoCompleted,
)

from ..protocol.common import BEFORE_CREATION
from .contracts import HarnessRuntimeClosed, ProcessIdentity, _CompletionReceipt, _completion_succeeded, _default_identity_reader, _failed_completion


_WATCHER_JOIN_TIMEOUT_SECONDS = 0.2

_PID_REUSED = "PID_REUSED: refusing to stop a different process identity"


class HarnessCwdMissingError(RuntimeError):
    """A harness launch target has no usable working directory."""

    code = "HARNESS_CWD_MISSING"
    permanent_start_failure = True


def validate_harness_cwd(spec: HarnessLaunchSpec) -> None:
    """Reject an explicit cwd before any launcher or incumbent side effect."""

    if spec.cwd is None:
        return
    path = Path(spec.cwd).expanduser().resolve(strict=False)
    if not path.is_dir():
        raise HarnessCwdMissingError(
            f"harness cwd does not exist or is not a directory: {path}"
        )


def _halt_reconnect(process: object) -> None:
    halt = getattr(process, "halt_reconnect", None)
    if callable(halt):
        halt()


@dataclass
class _OpenStart:
    """One start whose thread has not returned; given up, it was answered already."""

    refusal: HarnessProcessStarted
    answer: Future[object] = field(default_factory=Future)
    creating: bool = False
    unwanted: bool = False
    given_up: bool = False


class ProcessIoPort:
    """Bounded blocking-I/O pool returning typed, generation-fenced events."""

    def __init__(
        self,
        launcher: HarnessLauncher,
        *,
        emit: Callable[[object], tuple[AdmissionResult, int]],
        delivery_failed: Callable[[object, BaseException], None],
        generation_reader: Callable[[], int],
        identity_reader: Callable[[int], str | None] = _default_identity_reader,
        orphan_processes: OrphanProcessPort | None = None,
        orphan_processes_factory: OrphanProcessFactory | None = None,
        process_owner_factory: ProcessOwnerFactory | None = None,
        max_workers: int = 4,
        observe: Callable[[object], AdmissionResult] | None = None,
        actor_host=None,
    ) -> None:
        if actor_host is None:
            raise ValueError("process I/O port requires an actor host")
        if process_owner_factory is None:
            raise ValueError("process I/O port requires process_owner_factory")
        self._actor_host = actor_host
        self._launcher = launcher
        self._emit = emit
        self._observe = observe or (lambda event: self._emit(event)[0])
        self._delivery_failed = delivery_failed
        self._generation_reader = generation_reader
        self._identity_reader = identity_reader
        self._process_owner_factory = process_owner_factory
        self._owns_orphan_processes = orphan_processes is None
        if orphan_processes is not None:
            self._orphan_processes = orphan_processes
        else:
            if orphan_processes_factory is None:
                raise ValueError(
                    "process I/O port requires orphan_processes or orphan_processes_factory"
                )
            self._orphan_processes = orphan_processes_factory(
                identity_reader=identity_reader, actor_host=actor_host
            )
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, max_workers),
            thread_name_prefix="mobe-harness-io",
        )
        self._start_executor = ThreadPoolExecutor(
            max_workers=max(1, max_workers),
            thread_name_prefix="mobe-harness-start",
        )
        self._closed = False
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._in_flight: set[_CompletionReceipt] = set()
        self._process_owners: set[object] = set()
        self._starts_halted = False
        self._launching: dict[str, ManagedHarnessProcess] = {}
        self._starts: dict[str, _OpenStart] = {}
        self._slots = threading.BoundedSemaphore(max(1, max_workers) * 4)
        self._start_slots = threading.BoundedSemaphore(max(1, max_workers) * 4)

    def halt_starts(self) -> None:
        """Launch nothing more, and let no live worker reconnect.

        Safe from any thread and never waits.  A launch that already passed the
        check still ends as usual and is stopped with the others.
        """

        with self._lock:
            self._starts_halted = True
            processes = (*self._launching.values(), *self._process_owners)
        for process in processes:
            _halt_reconnect(process)

    def _track_launch(self, correlation_id: str, process: ManagedHarnessProcess) -> None:
        with self._lock:
            self._launching[correlation_id] = process
            halted = self._starts_halted or self._starts[correlation_id].unwanted
        if halted:
            _halt_reconnect(process)

    def end_start(self, correlation_id: str) -> None:
        """End one start: a preparation now, a ready wait once the program is known.

        The launcher stops that program. While it is being created nothing ends.
        """

        if self.give_up(correlation_id, "it was stopped"):
            return
        with self._lock:
            if (start := self._starts.get(correlation_id)) is not None:
                start.unwanted = True
            process = self._launching.get(correlation_id)
        _halt_reconnect(process)

    def give_up(self, correlation_id: str, why: str) -> bool:
        """Answer a start that creates nothing yet; what its thread still brings is void."""

        with self._lock:
            start = self._starts.get(correlation_id)
            if start is None or start.creating or start.given_up:
                return start is not None and start.given_up
            start.given_up = True
        start.answer.set_result(replace(
            start.refusal, error=TimeoutError(f"{start.refusal.harness_id} was not started: {why}")))
        return True

    def given_up_starts(self) -> dict[str, str]:
        with self._lock:
            return {key: start.refusal.harness_id for key, start in self._starts.items() if start.given_up}

    def _begin_creation(self, start: _OpenStart) -> None:
        """From here on a program may exist, so the start is waited for, never given up."""

        with self._lock:
            if start.given_up or start.unwanted:
                raise HarnessRuntimeClosed(f"{start.refusal.harness_id} was not started: it was stopped")
            start.creating = True

    def _run_start(self, start: _OpenStart, operation: Callable[[], object]) -> None:
        try:
            outcome = None if start.given_up else operation()
        except BaseException as error:
            outcome = _failed_completion(start.refusal, error)
        with self._lock:
            del self._starts[start.refusal.correlation_id]
        if not start.given_up:
            start.answer.set_result(outcome)

    def program_known(self, correlation_id: str) -> bool:
        with self._lock:
            return correlation_id in self._launching

    def start(
        self,
        correlation_id: str,
        harness_id: str,
        generation: int,
        version: int,
        spec: HarnessLaunchSpec,
        *,
        replace: tuple[ManagedHarnessProcess, ProcessIdentity | None] | None = None,
        begun: Callable[[], None] | None = None,
    ) -> None:
        """Launch on a start thread; ``begun`` runs when that thread takes it.

        The start timer hangs on ``begun``, so waiting for a thread is never
        reported as a launcher that did not answer.
        """

        start = _OpenStart(HarnessProcessStarted(
            correlation_id=correlation_id,
            generation=generation,
            version=version,
            harness_id=harness_id,
            pid=None,
            error=HarnessRuntimeClosed("process I/O port is overloaded"),
        ))

        def operation() -> HarnessProcessStarted:
            incumbent_stopped = None
            if begun is not None:
                begun()

            def refused() -> HarnessProcessStarted | None:
                if not (self._starts_halted or start.unwanted):
                    return None
                why = "it was stopped" if start.unwanted else "the daemon is stopping"
                return HarnessProcessStarted(
                    correlation_id=correlation_id,
                    generation=generation,
                    version=version,
                    harness_id=harness_id,
                    pid=None,
                    error=HarnessRuntimeClosed(f"{harness_id} was not started: {why}"),
                    incumbent_stopped=incumbent_stopped,
                )

            if (refusal := refused()) is not None:
                return refusal
            try:
                validated_args = (
                    validate_harness_launch_args(spec.harness, spec.args)
                    if managed_harness_args_supported(spec.harness)
                    else spec.args
                )
                validated_spec = (
                    spec
                    if validated_args == spec.args
                    else replace(spec, args=validated_args)
                )
                validate_harness_cwd(validated_spec)
            except BaseException as error:
                return HarnessProcessStarted(
                    correlation_id=correlation_id,
                    generation=generation,
                    version=version,
                    harness_id=harness_id,
                    pid=None,
                    error=error,
                )
            if replace is not None:
                self._begin_creation(start)
                old_process, old_identity = replace
                stopped, detail = self._stop_checked(
                    old_process, old_identity, harness_id=harness_id
                )
                incumbent_stopped = stopped or detail == _PID_REUSED or not old_process.running
                start.refusal = with_changes(start.refusal, incumbent_stopped=incumbent_stopped)
                start.creating = False
                if not stopped:
                    return HarnessProcessStarted(
                        correlation_id=correlation_id,
                        generation=generation,
                        version=version,
                        harness_id=harness_id,
                        pid=None,
                        error=RuntimeError(f"previous process did not stop: {detail or 'no reason given'}"),
                        incumbent_stopped=incumbent_stopped,
                    )
            if (refusal := refused()) is not None:
                return refusal
            try:
                created_identity: ProcessIdentity | None = None
                created_process: ManagedHarnessProcess | None = None
                watcher_thread: threading.Thread | None = None
                watcher_state: list[ProcessIdentity] | None = None
                custody_started = False
                watch_done = threading.Event()
                identity = ProcessIdentity(None, None)
                raw_process: ManagedHarnessProcess | None = None
                process: OwnedHarnessProcess | None = None
                launch_error: BaseException | None = None

                def own(raw: ManagedHarnessProcess) -> OwnedHarnessProcess:
                    return self._process_owner_factory(
                        raw,
                        observer=lambda token, facts: self._observe(
                            ProcessFactsObserved(harness_id, token, facts.running)
                        ),
                        actor_host=self._actor_host,
                        actor=validated_spec.name,
                    )

                def observe_created(raw: ManagedHarnessProcess) -> None:
                    nonlocal created_identity, created_process, custody_started, watcher_thread, watcher_state
                    if not validated_spec.headless:
                        return
                    self._track_launch(correlation_id, raw)
                    created_process = raw
                    (
                        created_identity,
                        watcher_thread,
                        watcher_state,
                    ) = self._observe_created_process(
                        harness_id, raw, watch_done
                    )
                    custody_started = True

                try:
                    BEFORE_CREATION.set(partial(self._begin_creation, start))
                    if not getattr(self._launcher, "asks_before_creation", False):
                        self._begin_creation(start)
                    start_with_observer = getattr(self._launcher, "start_with_observer", None)
                    if validated_spec.headless and callable(start_with_observer):
                        raw_process = start_with_observer(validated_spec, observe_created)
                    elif validated_spec.headless:
                        raw_process = self._launcher.start(validated_spec)
                    else:
                        from mobe.core.app.interface import terminal_errors

                        with terminal_errors():
                            raw_process = self._launcher.start(validated_spec)
                except BaseException as error:
                    launch_error = error
                    raise
                finally:
                    watch_done.set()
                    with self._lock:
                        self._launching.pop(correlation_id, None)
                    if watcher_thread is not None:
                        watcher_thread.join(_WATCHER_JOIN_TIMEOUT_SECONDS)
                    observed_process = (
                        raw_process if raw_process is not None else created_process
                    )
                    if observed_process is not None:
                        identity = self._capture_identity(observed_process)
                        if validated_spec.headless:
                            if custody_started:
                                latest_identity = (
                                    watcher_state[0]
                                    if watcher_state is not None
                                    else created_identity
                                )
                                if (
                                    identity != latest_identity
                                    and identity.pid is not None
                                ):
                                    self._orphan_processes.refresh_active_pid(
                                        harness_id,
                                        observed_process,
                                        pid=identity.pid,
                                        marker=identity.marker,
                                    )
                            else:
                                self._orphan_processes.observe_start(
                                    harness_id,
                                    observed_process,
                                    pid=identity.pid,
                                    marker=identity.marker,
                                )
                if raw_process is None:
                    raise RuntimeError("harness launcher returned no process")
                process = own(raw_process)
                if validated_spec.headless:
                    self._orphan_processes.observe_start(
                        harness_id, process, pid=identity.pid, marker=identity.marker
                    )
                with self._lock:
                    self._process_owners.add(process)
                    halted = self._starts_halted
                if halted:
                    _halt_reconnect(process)
            except BaseException as error:  # completion carries failures to actor
                if launch_error is not None and error is not launch_error:
                    launch_error.add_note(f"Could not reconcile launch custody: {error}")
                    error = launch_error
                left = raw_process if raw_process is not None else getattr(error, "unstopped_process", None)
                if left is not None:
                    try:
                        if process is None:
                            process = own(left)
                    except BaseException as own_error:
                        error.add_note(f"Could not take over the worker: {own_error}")
                    try:
                        (left if process is None else process).stop()
                        process = None
                    except BaseException as stop_error:
                        error.add_note(f"Could not stop the worker after launch handoff failed: {stop_error}")
                if process is not None:
                    with self._lock:
                        self._process_owners.add(process)
                return HarnessProcessStarted(
                    correlation_id=correlation_id,
                    generation=generation,
                    version=version,
                    harness_id=harness_id,
                    pid=identity.pid,
                    process=process,
                    identity_marker=identity.marker,
                    error=error,
                    incumbent_stopped=incumbent_stopped,
                )
            return HarnessProcessStarted(
                correlation_id=correlation_id,
                generation=generation,
                version=version,
                harness_id=harness_id,
                pid=identity.pid,
                process=process,
                identity_marker=identity.marker,
                incumbent_stopped=incumbent_stopped,
            )

        self._submit(
            operation,
            overload=start.refusal,
            open_start=start,
        )

    def stop(
        self,
        correlation_id: str,
        harness_id: str,
        generation: int,
        version: int,
        process: ManagedHarnessProcess,
        identity: ProcessIdentity | None,
    ) -> None:
        def operation() -> HarnessStopIoCompleted:
            stopped, detail = self._stop_checked(
                process, identity, harness_id=harness_id
            )
            return HarnessStopIoCompleted(
                correlation_id=correlation_id,
                generation=generation,
                version=version,
                harness_id=harness_id,
                stopped=stopped,
                detail=detail,
            )

        self._submit(
            operation,
            overload=HarnessStopIoCompleted(
                correlation_id=correlation_id,
                generation=generation,
                version=version,
                harness_id=harness_id,
                stopped=False,
                detail="process I/O port is overloaded",
            ),
        )

    def call(
        self,
        correlation_id: str,
        generation: int,
        version: int,
        operation: Callable[[], object],
    ) -> None:
        def run() -> HarnessCallIoCompleted:
            try:
                return HarnessCallIoCompleted(
                    correlation_id, generation, version, operation()
                )
            except BaseException as error:
                return HarnessCallIoCompleted(
                    correlation_id, generation, version, error=error
                )

        self._submit(
            run,
            overload=HarnessCallIoCompleted(
                correlation_id,
                generation,
                version,
                error=HarnessRuntimeClosed("process I/O port is overloaded"),
            ),
        )

    def close(self, deadline: float | None = None) -> bool:
        with self._condition:
            self._closed = True
        self._executor.shutdown(wait=False, cancel_futures=True)
        self._start_executor.shutdown(wait=False, cancel_futures=True)
        if deadline is None:
            deadline = time.monotonic()
        with self._condition:
            while self._in_flight:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            owners = tuple(self._process_owners)
        complete = True
        for owner in owners:
            if owner.detach(max(0.0, deadline - time.monotonic())):
                with self._lock:
                    self._process_owners.discard(owner)
            else:
                complete = False
        if complete and self._owns_orphan_processes:
            complete = self._orphan_processes.close(max(0.0, deadline - time.monotonic()))
        return complete

    @property
    def in_flight(self) -> int:
        with self._lock:
            return len(self._in_flight)

    def has_other_unprocessed(self, current_receipt: object) -> bool:
        """Check actor-visible work without releasing physical I/O custody.

        The actor is processing the current receipt. It has already handled
        acknowledged completions, but close still joins all their workers.
        """
        with self._lock:
            return any(
                receipt is not current_receipt and not receipt.processed
                for receipt in self._in_flight
            )

    def _submit(
        self,
        operation: Callable[[], object],
        *,
        overload: object,
        open_start: _OpenStart | None = None,
    ) -> None:
        """Queue one operation; starts never share threads or slots with the rest.

        A launcher call that never returns can then fill only the start lane,
        and stops, deliveries and other calls keep theirs.
        """

        executor = self._start_executor if open_start is not None else self._executor
        slots = self._start_slots if open_start is not None else self._slots
        with self._lock:
            if self._closed:
                raise HarnessRuntimeClosed("process I/O port is closed")
            if not slots.acquire(blocking=False):
                self._delivery_failed(
                    overload,
                    HarnessRuntimeClosed("process I/O port is overloaded"),
                )
                return
            try:
                if open_start is None:
                    future = executor.submit(operation)
                else:
                    self._starts[open_start.refusal.correlation_id] = open_start
                    queued, future = executor.submit(self._run_start, open_start, operation), open_start.answer
                    queued.add_done_callback(lambda done: done.cancelled() and open_start.answer.cancel())
            except BaseException as error:
                slots.release()
                self._delivery_failed(overload, error)
                return
            receipt = _CompletionReceipt()
            self._in_flight.add(receipt)

        def settle() -> None:
            try:
                completion = future.result()
            except CancelledError:
                completion = _failed_completion(
                    overload,
                    HarnessRuntimeClosed("process I/O operation was cancelled"),
                )
            except BaseException as error:
                completion = _failed_completion(overload, error)
            completion = replace(completion, processed_receipt=receipt)
            try:
                processed = self._handoff(completion, receipt)
                if (
                    not processed
                    and open_start is not None
                    and isinstance(completion, HarnessProcessStarted)
                    and completion.process is not None
                ):
                    self._stop_checked(
                        cast(ManagedHarnessProcess, completion.process),
                        ProcessIdentity(completion.pid, completion.identity_marker),
                        harness_id=completion.harness_id,
                    )
            finally:
                slots.release()
                with self._condition:
                    self._in_flight.remove(receipt)
                    self._condition.notify_all()

        def schedule_settlement(_future: object) -> None:
            # ``Future.add_done_callback`` runs inline when a fast operation
            # already finished.  Never let receipt waiting block the actor
            # thread that submitted the I/O work.
            threading.Thread(
                target=settle,
                name="mobe-harness-completion",
                daemon=True,
            ).start()

        future.add_done_callback(schedule_settlement)

    def _handoff(self, completion: object, receipt: _CompletionReceipt) -> bool:
        while True:
            if receipt.processed:
                return True
            generation = self._generation_reader()
            if receipt.claimed_by(generation):
                # Exactly one mailbox copy may be pending in a generation.
                # A long actor stall is not evidence of failure and cannot
                # release external-I/O custody.
                receipt.wait(0.01)
                continue
            admission, admitted_generation = self._emit(completion)
            if admission is AdmissionResult.ACCEPTED:
                receipt.claim(admitted_generation)
                receipt.wait(0.01)
                continue
            if admission is AdmissionResult.CLOSED:
                with self._lock:
                    permanently_closed = self._closed
                if permanently_closed:
                    if (
                        isinstance(completion, HarnessProcessStarted)
                        and completion.process is not None
                    ):
                        # A late child start can be safely compensated: it was
                        # never adopted by actor state, so stop that exact
                        # process identity before releasing worker custody.
                        self._delivery_failed(
                            completion,
                            HarnessRuntimeClosed(
                                "late harness start was not adopted"
                            ),
                        )
                        return False
                    if _completion_succeeded(completion):
                        # A successful external effect has no truthful failure
                        # translation.  Keep worker custody and let bounded
                        # drain report incomplete rather than inviting replay.
                        receipt.wait(0.05)
                        continue
                    self._delivery_failed(
                        completion,
                        HarnessRuntimeClosed(
                            "harness actor closed before I/O completion"
                        ),
                    )
                    return False
                # Guardian replacement has a short CLOSED interval.  Custody
                # stays with this worker and the exact completion is retried
                # against the replacement generation.
            time.sleep(0.002)

    def _observe_created_process(
        self,
        harness_id: str,
        process: ManagedHarnessProcess,
        watch_done: threading.Event,
    ) -> tuple[ProcessIdentity, threading.Thread, list[ProcessIdentity]]:
        identity = self._capture_identity(process)
        self._orphan_processes.observe_start(
            harness_id,
            process,
            pid=identity.pid,
            marker=identity.marker,
        )
        watcher_state = [identity]

        def watch_pid() -> None:
            observed_pid = identity.pid
            observed_marker = identity.marker
            marker_pid = identity.pid if identity.marker is not None else None
            while not watch_done.is_set():
                pid = self._capture_pid(process)
                marker: str | None = (
                    observed_marker if pid == observed_pid else None
                )
                if pid is not None and (pid != marker_pid or marker is None):
                    marker = self._identity_reader(pid)
                    marker_pid = pid
                if (
                    pid is not None
                    and marker is not None
                    and (pid != observed_pid or marker != observed_marker)
                ):
                    try:
                        self._orphan_processes.refresh_active_pid(
                            harness_id, process, pid=pid, marker=marker
                        )
                        observed_pid = pid
                        observed_marker = marker
                        watcher_state[0] = ProcessIdentity(pid, marker)
                    except BaseException:
                        self._stop_checked(
                            process,
                            ProcessIdentity(pid, marker),
                            harness_id=harness_id,
                        )
                        return
                if watch_done.wait(0.05):
                    return

        watcher = threading.Thread(
            target=watch_pid,
            name="mobe-harness-process-custody",
            daemon=True,
        )
        watcher.start()
        return identity, watcher, watcher_state

    def _capture_pid(self, process: ManagedHarnessProcess) -> int | None:
        pid = getattr(process, "pid", None)
        if isinstance(pid, int):
            return pid
        liveness = getattr(process, "liveness", None)
        if callable(liveness):
            candidate = getattr(liveness(), "pid", None)
            if isinstance(candidate, int):
                return candidate
        return None

    def _capture_identity(self, process: ManagedHarnessProcess) -> ProcessIdentity:
        pid = self._capture_pid(process)
        marker = self._identity_reader(pid) if isinstance(pid, int) else None
        return ProcessIdentity(pid, marker)

    def _recorded_identity_verdict(self, identity: ProcessIdentity) -> str:
        """Classify a recorded identity before stop signals anything.

        ``"reused"`` -- a live PID whose marker disagrees -- is the only
        refusal; ``"dead"`` (PID missing) must proceed, because a harness may
        have replaced its own child generation and a missing PID is not reuse.
        The component-wise owner fence is shared with ``mcp.channel`` so a
        marker-format skew is not read as reuse.

        ⚠️ Stop-path exception: the fence's own fail-safe for ``UNKNOWN``
        (PID alive but its marker cannot be read: EPERM, a vanished ps/procfs
        source, or no shared scheme) is *do not act*.  Here ``UNKNOWN`` maps to
        ``"alive"`` and stop proceeds.  That is safe ONLY because the actual
        signal gate is :meth:`OwnedProcessGroup.signal`, which re-reads the
        generation's PID + birth identity immediately before ``killpg`` and
        refuses a mismatch; ``_stop_checked`` is bookkeeping around that gate,
        not the gate itself.  If stop ever stops routing through
        ``OwnedProcessGroup``, UNKNOWN must become a refusal again.
        """

        from mobe.core.edge.api.mcp.channel.ownership import _OwnerProcessStatus, _owner_process_status

        status = _owner_process_status(
            identity.pid,
            identity.marker,
            read_identity=self._identity_reader,
        )
        if status is _OwnerProcessStatus.IDENTITY_MISMATCH:
            return "reused"
        if status is _OwnerProcessStatus.PID_MISSING:
            return "dead"
        return "alive"

    def _stop_checked(
        self,
        process: ManagedHarnessProcess,
        identity: ProcessIdentity | None,
        *,
        harness_id: str,
        interruption_reason: str | None = None,
    ) -> tuple[bool, str | None]:
        if (
            identity is not None
            and identity.pid is not None
            and identity.marker is not None
        ):
            verdict = self._recorded_identity_verdict(identity)
            if verdict == "reused":
                if isinstance(process, OwnedHarnessProcess):
                    if process.detach(1.0):
                        with self._lock:
                            self._process_owners.discard(process)
                return False, _PID_REUSED
            if verdict == "dead":
                # The recorded generation is gone (it may have been replaced by
                # a respawn inside the same harness process).  A missing PID is
                # not PID reuse: stop whatever this process owns now.  The
                # generation's own PID+birth-identity fence remains the
                # authority on which PID it may signal.
                identity = self._capture_identity(process)
            # "alive" AND the UNKNOWN case both fall through to process.stop().
            # UNKNOWN means "the marker could not be read", which the shared
            # fence treats as fail-safe-do-not-act; proceeding is safe only
            # because OwnedProcessGroup.signal() re-checks the birth identity
            # before killpg (see _recorded_identity_verdict).
        self._orphan_processes.observe_stop(
            harness_id,
            process,
            pid=None if identity is None else identity.pid,
            marker=None if identity is None else identity.marker,
        )
        try:
            if interruption_reason is not None and isinstance(
                process, DaemonInterruptibleHarnessProcess
            ):
                process.prepare_daemon_interruption(interruption_reason)
            process.stop()
            if isinstance(process, OwnedHarnessProcess):
                with self._lock:
                    self._process_owners.discard(process)
        except BaseException as error:
            self._orphan_processes.collect_once()
            return False, str(error)
        self._orphan_processes.collect_once()
        return True, None
