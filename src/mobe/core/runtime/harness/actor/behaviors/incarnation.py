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

A late process keeps its start open until a stop of it worked, see ProcessOwner.ended.
Nothing else counts as its end: a pid can name an earlier child of the same process.
_let_go keeps every process that a record loses, and blocks only a deletion until it ended.
"""

from mobe.core.runtime.ports import OwnedHarnessProcess
from mobe.kernel import ipc_errors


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
        self._start_inflight: dict[str, str] = {}
        self._start_stops: dict[str, tuple[str, object]] = {}
        self._start_keys: dict[str, str] = {}
        self._removals: tuple[tuple[str, object], ...] = ()

    def _agent_entity(self, actor: str) -> str | None:
        if self._agent_identity is None:
            return None
        try:
            return self._agent_identity.entity_token(actor)
        except Exception:
            return None

    def has_inflight_start(self, actor: str) -> bool:
        ended = self._ended_starts().values()
        return any(name == actor for name, _ in self._running_removals()) or any(name == actor and start not in ended for start, name in self._start_inflight.copy().items())

    def has_unstopped_process(self, actor: str) -> bool:
        return any(name == actor for name, _ in self._running_removals()) or any(self._start_inflight.get(start) == actor for start, _ in self._start_stops.copy().values())

    def _let_go(self, record) -> None:
        if record is not None:
            self._removals += ((record.spec.name, record.process),)
            record.process = None

    def _running_removals(self) -> tuple[tuple[str, object], ...]:
        return tuple(entry for entry in self._removals if isinstance(entry[1], OwnedHarnessProcess) and not entry[1].ended())

    def _ended_starts(self) -> dict[str, str]:
        return {stop: start for stop, (start, process) in self._start_stops.copy().items()
                if isinstance(process, OwnedHarnessProcess) and process.ended()}

    def _finish_ended_starts(self) -> None:
        self._removals = self._running_removals()
        for stop, start in self._ended_starts().items():
            self._start_stops.pop(stop)
            self._finish_start(start)

    def _finish_start(self, correlation: str) -> None:
        self._start_inflight.pop(correlation, None)
        self._start_keys.pop(correlation, None)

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
        self._let_go(record)
        record.identity = record.previous_run = None
        return False

    def _redeliver_completed_start(self, record) -> None:
        if record is not None and (done := record.completed_start) is not None:
            record.completed_start, record.attempt_kind = None, "explicit"
            self._on_start_completed(done)
            self._start_completed(done)

    def _start_completed(self, event) -> None:
        if any(start == event.correlation_id for start, _ in self._start_stops.values()):
            return
        record = self._records.get(event.harness_id)
        if record is not None and record.completed_start is event:
            return
        self._finish_start(event.correlation_id)

    def _stop_completed(self, event) -> None:
        self._finish_ended_starts()
