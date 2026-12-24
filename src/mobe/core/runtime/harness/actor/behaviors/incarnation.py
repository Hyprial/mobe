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

A daemon that begins to stop refuses starts at once, though this actor is told much
later (#2580).  A start that fails from then on says nothing about its Agent: it is
not tried again, and a failed restore is not saved, so the next daemon repeats it.
A stop that fails is still tried again until this actor is told: somebody asked for it.
"""

import uuid

from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand, HarnessProcessStarted
from mobe.core.runtime.ports import FailHarnessLifecycleCommand, OwnedHarnessProcess, UnfinishedHarnessStartsEnding
from mobe.kernel import LifecycleMutationRequest, ipc_errors

from ..contracts import ProcessIdentity, _EnsureFailureFence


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
        self._start_stops: dict[str, str] = {}
        self._stops_being_saved: dict[str, str] = {}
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

    def _open_starts(self, actor: str) -> list[HarnessProcessStarted | None]:
        """The late process, or None while the launcher has not returned, of each open start."""

        late = self._late_processes.copy()
        starts = [late.get(start) for start, (_, name, _) in self._start_inflight.copy().items() if name == actor]
        return [event for event in starts if event is None or not self._has_ended(event.process)]

    @staticmethod
    def _has_ended(process) -> bool:
        return isinstance(process, OwnedHarnessProcess) and process.ended()

    def _release_ended(self) -> None:
        for start, late in tuple(self._late_processes.items()):
            if self._has_ended(late.process):
                self._finish_start(start)
                del self._late_processes[start]

    def _start_unfinished(self, key: str) -> bool:
        return any(start[0] == key for start in self._start_inflight.values())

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

    def _starts_refused(self) -> bool:
        """Whether the daemon has begun to stop; safe to ask from any thread."""

        return self._closing or self._stopping()

    def _refuses_start(self, request) -> bool:
        return isinstance(request.payload, EnsureHarnessCommand) and self._starts_refused()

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
        self._start_inflight.pop(correlation, None)
        self._restore_starts.pop(correlation, None)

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
        record.process = record.identity = record.previous_run = None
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
        if event.correlation_id in self._late_processes:
            return
        record = self._records.get(event.harness_id)
        if record is not None and record.completed_start is event:
            return
        self._finish_start(event.correlation_id)

    def _stop_completed(self, event) -> None:
        self._start_stops.pop(event.correlation_id, None)
        self._release_ended()

    def _left_for_next_daemon(self, event) -> bool:
        """Whether a terminal that arrives once the daemon stops is kept, not stopped.

        The saved row decides, not how the terminal came about: the next daemon
        takes over exactly the live terminal whose session a running row names.
        Any other would have no owner, also one that names no session.  A start
        still in its lifecycle effect is undone with its row.

        An Agent somebody stopped must not run on.  While that request is being
        saved, ``_stops_being_saved`` tells; then its effect owns the key, and in
        the end the record is gone.  A later start of the same Agent has a new
        record, and a stop that could not be saved changes nothing.
        """

        key = event.harness_id
        record = self._records.get(key)
        session = getattr(event.process, "session_ref", None)
        if (
            not session
            or not self._starts_refused()
            or self._desired_state is None
            or record is None
            or record.starting
            or record.process is not None
            or key in self._stops_being_saved.values()
            or key in self._lifecycle_effect_resources
        ):
            return False
        return any(
            self._key(row) == key
            and not row.headless
            and row.status == "running"
            and row.session_ref == session
            for row in self._desired_state.load().harnesses
        )

    def _settle_late_process(self, event) -> None:
        """Stop a process whose start is over, or keep it for the next daemon.

        Until this actor is told to stop, somebody may still stop the Agent, so
        a kept terminal belongs to its record like any other running program.
        """

        if not self._left_for_next_daemon(event):
            self._stop_late_process(event)
        elif not self._closing:
            self._own_restarted_process(self._records[event.harness_id], event)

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
