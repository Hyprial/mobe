"""Process I/O port for the harness actor.

Potentially blocking launcher/process operations are handed to this port and
reported back as generation-fenced completions; the actor remains the only
writer of lifecycle state.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from dataclasses import replace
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
    HarnessDownloadNeededCommand,
    HarnessProcessStarted,
    HarnessStartPreparedCommand,
    HarnessStopIoCompleted,
)

from .contracts import HarnessRuntimeClosed, ProcessIdentity, _CompletionReceipt, _completion_succeeded, _default_identity_reader, _failed_completion


_WATCHER_JOIN_TIMEOUT_SECONDS = 0.2
_DOWNLOAD_ANSWER_SECONDS = 5.0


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
        self._closed = False
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._in_flight: set[_CompletionReceipt] = set()
        self._process_owners: set[object] = set()
        self._download_answers: dict[str, Future[bool]] = {}
        self._slots = threading.BoundedSemaphore(max(1, max_workers) * 4)

    def start(
        self,
        correlation_id: str,
        harness_id: str,
        generation: int,
        version: int,
        spec: HarnessLaunchSpec,
        *,
        replace: tuple[ManagedHarnessProcess, ProcessIdentity | None] | None = None,
        prepare_wait_seconds: float | None = 0.0,
    ) -> None:
        """Stop the process to replace, prepare the new one and launch it.

        A running process is only handed over after ``prepare``, and its start
        has no ``prepare_wait_seconds``.  Otherwise ``replace`` is a process
        that has already ended.  The actor has given it up, and a start that
        waits for a dependency ends without a launch.  It is therefore reaped
        before the preparation: nobody would do it afterwards.  The start timer
        covers both, so the stop shortens the wait.

        """

        def operation() -> HarnessProcessStarted:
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
                stopping = 0.0
                if replace is not None:
                    began = time.monotonic()
                    old_process, old_identity = replace
                    stopped, detail = self._stop_checked(
                        old_process, old_identity, harness_id=harness_id
                    )
                    if not stopped:
                        raise RuntimeError(detail or "incumbent harness did not stop")
                    stopping = time.monotonic() - began
                if prepare_wait_seconds is not None and self.prepare(
                    correlation_id,
                    harness_id,
                    generation,
                    validated_spec,
                    max(0.0, prepare_wait_seconds - stopping),
                ):
                    self._observe(
                        HarnessStartPreparedCommand(
                            correlation_id, generation, version, harness_id
                        )
                    )
            except BaseException as error:
                return HarnessProcessStarted(
                    correlation_id=correlation_id,
                    generation=generation,
                    version=version,
                    harness_id=harness_id,
                    pid=None,
                    error=error,
                )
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

                def observe_created(raw: ManagedHarnessProcess) -> None:
                    nonlocal created_identity, created_process, custody_started, watcher_thread, watcher_state
                    if not validated_spec.headless:
                        return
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
                process = self._process_owner_factory(
                    raw_process,
                    observer=lambda token, facts: self._observe(
                        ProcessFactsObserved(harness_id, token, facts.running)
                    ),
                    actor_host=self._actor_host,
                    actor=validated_spec.name,
                )
                if validated_spec.headless:
                    self._orphan_processes.observe_start(
                        harness_id, process, pid=identity.pid, marker=identity.marker
                    )
                with self._lock:
                    self._process_owners.add(process)
            except BaseException as error:  # completion carries failures to actor
                if launch_error is not None and error is not launch_error:
                    launch_error.add_note(f"Could not reconcile launch custody: {error}")
                    error = launch_error
                if raw_process is not None:
                    try:
                        (process if process is not None else raw_process).stop()
                    except BaseException as stop_error:
                        error.add_note(f"Could not stop the worker after launch handoff failed: {stop_error}")
                return HarnessProcessStarted(
                    correlation_id=correlation_id,
                    generation=generation,
                    version=version,
                    harness_id=harness_id,
                    pid=identity.pid,
                    identity_marker=identity.marker,
                    error=error,
                )
            return HarnessProcessStarted(
                correlation_id=correlation_id,
                generation=generation,
                version=version,
                harness_id=harness_id,
                pid=identity.pid,
                process=process,
                identity_marker=identity.marker,
            )

        self._submit(
            operation,
            overload=HarnessProcessStarted(
                correlation_id=correlation_id,
                generation=generation,
                version=version,
                harness_id=harness_id,
                pid=None,
                error=HarnessRuntimeClosed("process I/O port is overloaded"),
            ),
            orphan_start=True,
        )

    @property
    def prepares_starts(self) -> bool:
        """Whether a start may have to wait for something before its launch."""

        return callable(getattr(self._launcher, "prepare_start", None))

    def prepare(
        self,
        start_id: str,
        harness_id: str,
        generation: int,
        spec: HarnessLaunchSpec,
        wait_seconds: float,
    ) -> bool:
        """Prepare what a launch of ``spec`` needs on the calling thread.

        No download begins for it before the actor has answered
        :class:`HarnessDownloadNeededCommand`.  That holds for every caller:
        the download is shared, and others may still have to be stored.
        """

        return self.prepares_starts and self._launcher.prepare_start(
            spec,
            wait_seconds,
            lambda reason: self._may_download(start_id, generation, harness_id, reason, spec),
        )

    def follow_preparation(self, harness_id: str, spec: HarnessLaunchSpec) -> None:
        """Carry on the preparation of ``spec`` on the calling thread, awaiting no download.

        Its next attempt needs the same permission as one for a start.
        """

        if self.prepares_starts:
            follow_id = f"harness:follow:{uuid.uuid4().hex}"
            self._launcher.prepare_start(
                spec,
                0.0,
                lambda reason: self._may_download(
                    follow_id, 0, harness_id, reason, spec, following=True
                ),
            )

    def _may_download(
        self,
        start_id: str,
        generation: int,
        harness_id: str,
        reason: str,
        spec: HarnessLaunchSpec,
        *,
        following: bool = False,
    ) -> bool:
        """Await the actor's answer on this I/O thread; without one it is no."""

        answer: Future[bool] = Future()
        with self._lock:
            self._download_answers[start_id] = answer
        try:
            admission = self._observe(
                HarnessDownloadNeededCommand(
                    f"harness:download:{uuid.uuid4().hex}",
                    generation, harness_id, start_id, reason, spec, following,
                )
            )
            return admission is AdmissionResult.ACCEPTED and answer.result(
                _DOWNLOAD_ANSWER_SECONDS
            )
        except TimeoutError:
            return False
        finally:
            with self._lock:
                self._download_answers.pop(start_id, None)

    def answer_download(self, start_id: str, allowed: bool) -> None:
        with self._lock:
            answer = self._download_answers.pop(start_id, None)
        if answer is not None:
            answer.set_result(allowed)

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

    def renew_preparation(self, spec: HarnessLaunchSpec) -> None:
        renew = getattr(self._launcher, "renew_preparation", None)
        if callable(renew):
            renew(spec)

    def close_preparation(self, timeout: float) -> None:
        """Stop a dependency preparation; waiting starts settle at once."""

        with self._lock:
            unanswered = tuple(self._download_answers)
        for start_id in unanswered:
            self.answer_download(start_id, False)
        close = getattr(self._launcher, "close_preparation", None)
        if callable(close):
            close(timeout)

    def close(self, deadline: float | None = None) -> bool:
        with self._condition:
            self._closed = True
        self._executor.shutdown(wait=False, cancel_futures=True)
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
        orphan_start: bool = False,
    ) -> None:
        with self._lock:
            if self._closed:
                raise HarnessRuntimeClosed("process I/O port is closed")
            if not self._slots.acquire(blocking=False):
                self._delivery_failed(
                    overload,
                    HarnessRuntimeClosed("process I/O port is overloaded"),
                )
                return
            try:
                future = self._executor.submit(operation)
            except BaseException as error:
                self._slots.release()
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
                    and orphan_start
                    and isinstance(completion, HarnessProcessStarted)
                    and completion.process is not None
                ):
                    self._stop_checked(
                        cast(ManagedHarnessProcess, completion.process),
                        ProcessIdentity(completion.pid, completion.identity_marker),
                        harness_id=completion.harness_id,
                    )
            finally:
                self._slots.release()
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
                return False, "PID_REUSED: refusing to stop a different process identity"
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
