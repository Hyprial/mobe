"""Incarnation fence and start tracking owned by the harness mailbox.

No durable authority lives here.  ``_lifecycle_entity_error`` compares a
lifecycle request's expected incarnation with the identity projection.  A
launcher timeout does not finish its I/O: the start correlation stays tracked
until the process is owned by the runtime or its late cleanup positively
completes, and that tracking is the start admission width's accounting.
A returned automatic restart waits for the reconcile tick; a command that comes
first redelivers it, to adopt it or, once its generation is over, to stop it.

A record owns its process until that has ended or a new one is adopted.  Only the
start's I/O completion tells what became of a replaced process (incumbent_stopped:
None never asked, True ended, False still there).  A start time-out decides nothing:
the old process stays out of delivery, and no other start runs for the key, so one
job at most can stop a process.  A managed start waits for it up to its own deadline.
Undoing a failed start ends only a process of that same start (launch_attempt_token).

_late_processes holds each late process until a stop of it worked, see ProcessOwner.ended.
Nothing else counts as its end: a pid can name an earlier child of the same process.
A process that a record loses joins them (_let_go), but blocks only a deletion.
While a launcher call is open, nothing launches that member again (_start_unfinished), with
whatever harness: it may have started its program already. A managed start waits for its one call.
_left_rows: the rows an earlier daemon saved, as found at start; a new start can take one over.
"""

import uuid

from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand, HarnessProcessStarted
from mobe.core.runtime.ports import (
    EndUnfinishedHarnessStartsCommand,
    FailHarnessLifecycleCommand,
    OwnedHarnessProcess,
    UnfinishedHarnessStartsEnding,
)
from mobe.kernel import (
    AdmissionResult,
    LifecycleMutationRequest,
    ProcessLivenessProbeError,
    ProcessLivenessState,
    ipc_errors,
    probe_process_group_or_pid,
)

from ..contracts import ProcessIdentity, _EnsureFailureFence


_START_WAITS = (
    "No program is known yet: the start may be waiting for its turn, or be stuck in its preparation "
    "(working folder, disk). Stopping cannot end that. Check that the working folder can be opened, wait a "
    "moment and look again. Only if this stays, restart the daemon: `mobe daemon restart`."
)
_START_KNOWN = "You can stop it and try again."


class _IncarnationBehavior:
    def _lifecycle_entity_error(self, request) -> tuple[str, str] | None:
        expected = request.expected_entity_token
        if expected is None:
            return None
        if self._agent_identity is None:
            return (ipc_errors.LIFECYCLE_INCARNATION_UNSUPPORTED,
                    "Harness owner has no incarnation projection port")
        payload = request.payload
        spec = getattr(payload, "spec", None)
        actor = getattr(spec, "name", None) if spec is not None else getattr(payload, "name", None)
        if not isinstance(actor, str) or not actor:
            return (ipc_errors.INVALID_ARGUMENT, "Harness lifecycle payload has no actor")
        current = self._agent_entity(actor)
        if current is None:
            return (ipc_errors.TRANSFER_CUSTODY_UNAVAILABLE,
                    "Harness owner cannot resolve incarnation")
        if current != expected:
            return (ipc_errors.AGENT_INCARNATION_MISMATCH,
                    "Harness lifecycle incarnation changed")
        return None

    def _init_start_tracking(self) -> None:
        self._start_inflight: dict[str, tuple[str, str, str]] = {}
        self._late_processes: dict[str, HarnessProcessStarted] = {}
        self._let_go_names: dict[str, str] = {}
        self._start_stops: dict[str, str] = {}
        self._starts_being_saved: dict[str, list[FailHarnessLifecycleCommand]] = {}
        self._starts_being_applied: dict[
            str, tuple[LifecycleMutationRequest, list[FailHarnessLifecycleCommand], int]
        ] = {}

    def _agent_entity(self, actor: str) -> str | None:
        if self._agent_identity is None:
            return None
        try:
            return self._agent_identity.entity_token(actor)
        except Exception:
            return None

    def has_inflight_start(self, actor: str) -> bool:
        return bool(self._open_starts(actor))

    def has_unstopped_process(self, actor: str) -> bool:
        return any(self._open_starts(actor))

    def start_waits(self, actor: str) -> str | None:
        """What to do while no program is known, which does not say that there is none."""

        starts = self._start_inflight.copy().items()
        known = self.has_unstopped_process(actor) or any(
            name == actor and self._io.program_known(start) for start, (_, name, _) in starts)
        return None if known else _START_WAITS

    def _open_starts(self, actor: str) -> list[HarnessProcessStarted | None]:
        """The late process, or None while the launcher has not returned, of each open start."""

        late = self._late_processes.copy()
        names = {start: name for start, (_, name, _) in self._start_inflight.copy().items()} | self._let_go_names.copy()
        starts = [late.get(start) for start, name in names.items() if name == actor]
        return [event for event in starts if event is None or not self._has_ended(event.process)]

    def left_running(self, actor: str, keys: set[str]) -> tuple[int, bool] | None:
        """The pid of a program of an earlier daemon not seen ended now, and whether it is that program for sure."""

        for row in self._left_rows:
            key, pid, marker = row["harnessId"], row["pid"], row["marker"]
            if pid is not None and (key in keys or key.partition(":")[2] == actor) and self._may_run(pid, marker):
                return pid, marker is not None and self._io._identity_reader(pid) == marker
        return None

    def _may_run(self, pid: int, marker: str | None) -> bool:
        """Only another identity, or neither the pid nor its group being there, shows the end.

        The pid counts by itself: a Pi or Agy child leads no process group.
        """

        try:
            verdict = self._io._recorded_identity_verdict(ProcessIdentity(pid, marker or ""))
            if verdict == "dead":
                return probe_process_group_or_pid(pid).state is not ProcessLivenessState.DEAD
            return verdict == "alive" or marker is None
        except ProcessLivenessProbeError:
            return True

    @staticmethod
    def _has_ended(process) -> bool:
        return isinstance(process, OwnedHarnessProcess) and process.ended()

    def _let_go(self, key: str, record) -> HarnessProcessStarted | None:
        if record is None or record.process is None:
            return None
        identity = record.identity or ProcessIdentity(None, None)
        late = HarnessProcessStarted(
            uuid.uuid4().hex, record.generation, self._version, key, identity.pid, record.process, identity.marker)
        self._late_processes[late.correlation_id] = late
        self._let_go_names[late.correlation_id] = record.spec.name
        record.process = None
        return late

    def _release_ended(self) -> None:
        for start, late in tuple(self._late_processes.items()):
            if self._has_ended(late.process):
                del self._late_processes[start]
                self._finish_start(start)

    def _start_unfinished(self, key: str, name: str) -> str | None:
        """The key of the open start of the same member of the same Agent, whatever its harness."""

        member = key.partition(":")[2]
        return next((held for held, actor, _ in self._start_inflight.values()
                     if actor == name and held.partition(":")[2] == member), None)

    def _end_open_starts(self, key: str) -> None:
        for correlation, held in self._start_threads.items():
            if held == key:
                self._io.end_start(correlation)

    def left_by_start(self, key: str) -> str | None:
        """What the user can do about a program that the last start left; a pid only if it is that program for sure."""

        starts = self._start_inflight.copy()
        for start, late in self._late_processes.copy().items():
            record_key, name, kind = starts.get(start, ("", "", ""))
            if key not in (record_key, f"{kind}:{name}"):
                continue
            sure = late.identity_marker is not None and self._io._identity_reader(late.pid) == late.identity_marker
            return (f"The program of the last start of {key} may still run. It is stopped again automatically: wait a moment, then "
                    f"start it again. If this stays, {f'end process {late.pid}' if sure else 'close that program if you still see it'}. "
                    "If a start is still refused then, restart the computer.")
        return None

    def _on_end_unfinished_starts(self, command) -> None:
        """Fence every matching start operation; each settles on its own.

        The operation, not one process, owns the retries: fencing it cancels
        them and stops a process that still arrives.  An end settles only once
        no launcher call of that start is left.  A start whose request is still
        being saved has launched nothing: its end waits for that save.
        """

        starts = []
        requests = {
            request.attempt_token: (self._key(request.payload.spec), request)
            for request, _waiting, _saves in self._starts_being_applied.values()
        }
        requests.update(
            (request.attempt_token, (key, request))
            for key, (request, _provenance) in self._lifecycle_effect_requests.items()
        )
        for key, request in requests.values():
            if not isinstance(request.payload, EnsureHarnessCommand):
                continue
            spec = request.payload.spec
            names = {spec.name, f"{spec.harness}:{spec.name}"}
            if command.harness not in (None, spec.harness) or (
                command.targets is not None and names.isdisjoint(command.targets)
            ):
                continue
            correlation = f"{command.correlation_id}:{len(starts)}"
            starts.append((key, correlation))
            end = FailHarnessLifecycleCommand(
                correlation, request, ipc_errors.HARNESS_START_FAILED,
                f"{key} was stopped before it finished starting",
            )
            applying = self._starts_being_applied.get(request.attempt_token)
            if applying is None:
                self._on_fail_lifecycle(end)
            else:
                applying[1].append(end)
        self._emit_event(UnfinishedHarnessStartsEnding(command.correlation_id, tuple(starts)))

    def halt_starts(self) -> bool:
        """Start no process from now on; the daemon has begun to stop.

        This is not ``close_runtime``: results, stops and saves go on as before.
        The launch threads read the flag themselves, so a full or slow mailbox
        cannot let one more process through.  The command only answers sooner
        whoever waits for a start.  False means that it was not admitted.
        """

        with self._generation_lock:
            self._starts_halted = True
        if self._io is not None:
            self._io.halt_starts()
        command = EndUnfinishedHarnessStartsCommand(f"harness:halt:{uuid.uuid4().hex}", None, None)
        return self._admit(command) is AdmissionResult.ACCEPTED

    def _start_refused(self, request) -> bool:
        return self._starts_halted and isinstance(request.payload, EnsureHarnessCommand)

    def _defer_halted_restores(self) -> None:
        """Hand back every restore target that no launch was begun for."""

        if not self._starts_halted:
            return
        for key, record in tuple(self._records.items()):
            if record.restore_batch is not None and not record.starting:
                self._end_restore_claim(key, record)

    def _abandon_start(self, key: str, record) -> None:
        """End a start that the stopping daemon refused or cut short.

        It says nothing about the Agent: no failure is counted, saved or
        announced, so the next daemon restores the Agent as before.
        """

        record.starting = False
        record.restart_after = None
        correlation = record.explicit_correlation_id
        if correlation is not None:
            record.explicit_correlation_id = None
            self._reject_correlation(
                correlation, ipc_errors.HARNESS_RUNTIME_CLOSING,
                f"{key} was not started: the daemon is stopping",
            )
        self._end_restore_claim(key, record)

    def _start_withdrawn(self, request) -> bool:
        """Whether this start operation was ended; its retries then end too.

        Ending it cancels the retry timer it knows.  A failure whose count is
        still being saved, a timer that just fired and an apply still being
        saved arrive later, and would launch the Agent again.
        """

        applying = self._starts_being_applied.get(request.attempt_token)
        return isinstance(request.payload, EnsureHarnessCommand) and (
            request.attempt_token in self._lifecycle_ensure_failure_fences
            or request.attempt_token in self._lifecycle_failures
            or (applying is not None and bool(applying[1]))
        )

    def _start_applying(self, request) -> None:
        """Count the saves: a caller that gave up may submit the same start again."""

        token = request.attempt_token
        _request, waiting, saves = self._starts_being_applied.get(token, (request, [], 0))
        self._starts_being_applied[token] = (request, waiting, saves + 1)

    def _start_applied(self, request) -> None:
        """The last save has ended, well or not: settle who ended the start meanwhile."""

        token = request.attempt_token
        _request, waiting, saves = self._starts_being_applied.pop(token, (request, [], 0))
        if saves > 1:
            self._starts_being_applied[token] = (request, waiting, saves - 1)
            return
        for command in waiting:
            self._on_fail_lifecycle(command)

    def _own_restarted_process(self, record, completed) -> None:
        record.process = completed.process
        record.identity = ProcessIdentity(completed.pid, completed.identity_marker)
        record.process_generation = record.generation
        record.last_error = None
        record.failures = 0
        record.started_at = self._clock()
        record.restart_after = None
        record.restore_failed_terminal = False

    def _finish_start(self, correlation: str) -> None:
        if correlation in self._late_processes:
            return
        self._start_inflight.pop(correlation, None)
        self._restore_starts.pop(correlation, None)
        self._let_go_names.pop(correlation, None)

    def _remember_run(self, record) -> None:
        if record.process is not None and record.previous_run is None:
            record.previous_run = {name: getattr(record, name) for name in (
                "spec", "early_exits", "launch_attempt_token", "delivery_member",
                "observation_entity_token", "observation_binding_revision")}

    def _keep_run(self, record) -> bool:
        for name, value in (record.previous_run or {}).items():
            setattr(record, name, value)
        record.previous_run = None
        return record.process is not None

    def _settle_incumbent(self, record, event) -> bool:
        if record is None or record.process is None or record.attempt_correlation_id != event.correlation_id:
            return False
        record.retiring = False
        if event.incumbent_stopped is False:
            record.stuck_generation = record.process_generation
        if not event.incumbent_stopped:
            record.last_error = str(event.error)
            return self._keep_run(record)
        self._let_go(event.harness_id, record)
        record.identity = record.previous_run = None
        return False

    def _redeliver_completed_start(self, record) -> None:
        """Settle a returned restart now, for a command that decides this Agent.

        A restart that failed left no process, and the command replaces its
        verdict, so it is not counted or saved as a failure.
        """

        if record is None or (done := record.completed_start) is None:
            return
        record.completed_start = None
        if done.process is None:
            record.starting = False
        else:
            record.attempt_kind = "explicit"
            self._on_start_completed(done)
        self._start_completed(done)

    def _start_completed(self, event) -> None:
        record = self._records.get(event.harness_id)
        if record is not None and record.completed_start is event:
            return
        self._finish_start(event.correlation_id)

    def _stop_completed(self, event) -> None:
        start = self._start_stops.pop(event.correlation_id, None)
        late = self._late_processes.get(start)
        if event.stopped and late is not None and not isinstance(late.process, OwnedHarnessProcess):
            del self._late_processes[start]
            self._finish_start(start)
        self._release_ended()

    def _stop_late_process(self, event) -> None:
        """Stop a process nobody waits for any more; a tick repeats a failed stop."""

        self._late_processes[event.correlation_id] = event
        correlation = uuid.uuid4().hex
        self._start_stops[correlation] = event.correlation_id
        self._io.stop(
            correlation,
            event.harness_id,
            event.generation,
            self._version,
            event.process,
            ProcessIdentity(event.pid, event.identity_marker),
        )

    def _track_late_stop(self, correlation: str, process) -> None:
        for start, late in self._late_processes.items():
            if late.process is process:
                self._start_stops[correlation] = start

    def _stop_not_submitted(self, correlation: str) -> None:
        """A stop the full I/O port refused never completes: leave it to a tick."""

        self._start_stops.pop(correlation, None)
        fenced = self._lifecycle_ensure_failure_stops.pop(correlation, None)
        fence = self._lifecycle_ensure_failure_fences.get(fenced[0]) if fenced else None
        if fence is not None:
            fence.unstopped.append(fenced[1:])

    def _repeat_failed_stops(self) -> None:
        """Stop again what a failed stop left running, or nothing ever would."""

        self._release_ended()
        for attempt_token, fence in tuple(self._lifecycle_ensure_failure_fences.items()):
            if fence.unstopped:
                self._drive_ensure_failure_fence(attempt_token)
        fenced = [
            process for fence in self._lifecycle_ensure_failure_fences.values()
            for _key, _generation, process, _identity in fence.unstopped
        ]
        stopping = set(self._start_stops.values())
        for start, late in tuple(self._late_processes.items()):
            if start not in stopping and not any(late.process is item for item in fenced):
                self._stop_late_process(late)

    def _wait_for_save(self, command: FailHarnessLifecycleCommand) -> bool:
        """Hold back the end of a start that succeeded and is being saved.

        Undoing it now would drop the row and the record of a live process.
        Once saved, it is an ordinary running Agent and success stands.
        """

        waiting = self._starts_being_saved.get(command.request.attempt_token)
        if waiting is None:
            return False
        waiting.append(command)
        return True

    def _start_saved(self, request) -> None:
        """The save has ended, well or not: settle who waited for it."""

        for command in self._starts_being_saved.pop(request.attempt_token, ()):
            self._on_fail_lifecycle(command)

    def _fence_running_process(self, fence: _EnsureFailureFence) -> None:
        """A failed start that already has its process stops it before the undo."""

        key = self._key(fence.request.payload.spec)
        active = self._lifecycle_effect_requests.get(key)
        record = self._records.get(key)
        if (
            active is None
            or active[0].attempt_token != fence.request.attempt_token
            or record is None
            or record.usable_process is None
            or record.launch_attempt_token != fence.request.attempt_token
            or not record.process.running
        ):
            return
        fence.unstopped.append((key, record.generation, record.process, record.identity))
        record.retiring = True
