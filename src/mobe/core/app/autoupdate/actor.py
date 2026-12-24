"""Actor-owned update scheduling with independent policy and upgrade effects."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from uuid import uuid4

from mobe.kernel import ActorSpec, AdmissionResult, EffectCompleted, EffectRequest

from . import InProcessAutoUpdateScheduler, SCHEDULE, next_scheduled_run, updates
from .retry import RetryJournal, RetryView


@dataclass(frozen=True, slots=True)
class CalendarObserved:
    now: datetime


@dataclass(frozen=True, slots=True)
class TriggerUpdate:
    reason: str
    now: datetime


@dataclass(frozen=True, slots=True)
class ObservePolicy:
    operation_id: str


@dataclass(slots=True)
class _PolicyRead:
    ready: threading.Event = field(default_factory=threading.Event)
    enabled: bool | None = None
    error: str | None = None
    abandoned: bool = False


@dataclass(frozen=True, slots=True)
class RunUpdate:
    reason: str
    next_slot: datetime


@dataclass(frozen=True, slots=True)
class ReadPolicy:
    recover: bool = False


@dataclass(frozen=True, slots=True)
class UpdateCompleted:
    enabled: bool
    view: RetryView
    exit_code: int | None = None
    skip_reason: str | None = None
    recovered: bool = False


class AutoUpdateAuthority:
    schedule = SCHEDULE

    def __init__(self, *, actor_host=None, scheduler=None, **options):
        if actor_host is None or scheduler is None:
            raise ValueError("auto-update requires an actor host and scheduler")
        self._policy = InProcessAutoUpdateScheduler(**options)
        self._mobe_home = self._policy._mobe_home
        self._journal = RetryJournal(self._policy.state_dir, self._policy._emit)
        self.settings = updates.UpdateSettings(self._policy._resolved_home(), on_disabled=self._cancel_retries)
        self._guard = threading.Lock()
        self._policy_reads: dict[str, _PolicyRead] = {}
        self._policy_read_capacity = 8
        self._started = False
        self._recovered = False
        self._closed = False
        self._reserved = False
        self._active = False
        self._next_run: datetime | None = None
        self._retry_at: datetime | None = None
        self._revision = 0
        self._last_triggered = None
        self._last_reason = None
        self._last_exit_code = None
        self._last_skip_reason = None
        self._last_error = None
        self._enabled = None
        self._last_run = b"null"
        self._sequence = 0
        self._run_operation = None
        self._policy_operation = None
        self._queued_trigger = None
        self.stop_incomplete_stage: str | None = None
        self._scheduler = scheduler
        cell = actor_host.spawn(ActorSpec(name="auto-update", handler_factory=lambda: self._receive, mailbox_capacity=8))
        run_effects = None
        try:
            run_effects = actor_host.effect_lane(name="mobe-autoupdate", execute=self._execute, complete=cell.tell, capacity=1)
            self._policy_effects = actor_host.effect_lane(
                name="mobe-autoupdate-policy", execute=self._read_policy, complete=cell.tell,
                capacity=self._policy_read_capacity + 1,
            )
            self._effects = run_effects
            self._cell = cell
        except BaseException as error:
            try:
                if run_effects is not None and not run_effects.close(5.0):
                    error.add_note("auto-update run lane did not stop during construction rollback")
                if not cell.stop(5.0):
                    error.add_note("auto-update actor did not stop during construction rollback")
            except BaseException as cleanup_error:
                error.add_note(f"auto-update rollback raised {type(cleanup_error).__name__}: {cleanup_error}")
            raise

    def start(self):
        with self._guard:
            if self._started or self._closed:
                return
            self._started = True
        self._cell.tell(CalendarObserved(self._policy.now()))

    def trigger(self, reason="manual"):
        with self._guard:
            if self._closed or self._reserved:
                return False
            self._reserved = True
            admission = self._cell.tell(TriggerUpdate(reason, self._policy.now()))
            if admission is not AdmissionResult.ACCEPTED:
                self._reserved = False
            return admission is AdmissionResult.ACCEPTED

    def _auto_upgrade_enabled(self, *, timeout: float = 2.0) -> bool:
        """Compatibility read through the bounded policy effect owner."""
        operation_id = f"policy-read:{uuid4().hex}"
        reply = _PolicyRead()
        with self._guard:
            if self._closed or len(self._policy_reads) >= self._policy_read_capacity:
                raise RuntimeError("auto-update policy read is closed or overloaded")
            self._policy_reads[operation_id] = reply
        admission = self._cell.tell(ObservePolicy(operation_id))
        if admission is not AdmissionResult.ACCEPTED:
            with self._guard:
                self._policy_reads.pop(operation_id, None)
            raise RuntimeError(f"auto-update policy admission is {admission.value}")
        if not reply.ready.wait(max(0.0, timeout)):
            with self._guard:
                if not reply.ready.is_set():
                    reply.abandoned = True
                    raise TimeoutError("accepted auto-update policy read is unsettled")
        with self._guard:
            self._policy_reads.pop(operation_id, None)
            result, error = reply.enabled, reply.error
        if error is not None or result is None:
            raise RuntimeError(error or "auto-update policy read had no result")
        return result

    def _settle_policy_read(self, operation_id, *, enabled=None, error=None):
        reply = self._policy_reads.get(operation_id)
        if reply is not None:
            reply.enabled = enabled
            reply.error = error
            reply.ready.set()
            if reply.abandoned:
                self._policy_reads.pop(operation_id, None)

    def _receive(self, command):
        if isinstance(command, ObservePolicy):
            admission = self._policy_effects.submit(EffectRequest(command.operation_id, 1, ReadPolicy()))
            if admission is not AdmissionResult.ACCEPTED:
                with self._guard:
                    self._settle_policy_read(command.operation_id, error=f"auto-update policy effect {admission.value}")
        elif isinstance(command, CalendarObserved):
            self._calendar(command.now)
        elif isinstance(command, TriggerUpdate):
            self._begin(command)
        elif isinstance(command, EffectCompleted):
            self._complete(command)
        else:
            raise TypeError("unsupported auto-update command")

    def _calendar(self, now):
        with self._guard:
            if self._closed:
                return
            if self._next_run is None:
                self._next_run = next_scheduled_run(now)
            update = None
            if self._recovered:
                update, self._queued_trigger = self._queued_trigger, None
                schedule_due = now >= self._next_run
                retry_due = self._retry_at is not None and now >= self._retry_at and self._enabled is not False
                if schedule_due:
                    self._next_run = next_scheduled_run(now)
                    self._retry_at = None
                if not self._reserved and (schedule_due or retry_due):
                    self._reserved = True
                    update = TriggerUpdate("schedule" if schedule_due else "retry", now)
        if update is not None:
            self._begin(update)
        else:
            self._refresh_policy()
        self._schedule()

    def _complete(self, command):
        run = command.operation_id.startswith("run:")
        policy_read = command.operation_id.startswith("policy-read:")
        lane = self._effects if run else self._policy_effects
        if command.generation != 1:
            lane.acknowledge(command.operation_id, command.generation)
            return
        recovered = False
        with self._guard:
            value = command.result
            current = self._run_operation if run else self._policy_operation
            if policy_read:
                if value is not None:
                    self._apply_view(value.enabled, value.view)
                self._settle_policy_read(
                    command.operation_id, enabled=value.enabled if value else None, error=command.error,
                )
            elif command.operation_id == current:
                self._last_error = command.error
                if value is not None:
                    recovered = value.recovered
                    self._apply_view(value.enabled, value.view, recovering=recovered)
                if run:
                    if command.error is not None:
                        self._recovered = False
                    self._last_exit_code = value.exit_code if value else None
                    self._last_skip_reason = value.skip_reason if value else None
                    self._reserved = self._active = False
                    self._run_operation = None
                else:
                    self._recovered |= recovered
                    self._policy_operation = None
        lane.acknowledge(command.operation_id, command.generation)
        if recovered:
            self._calendar(self._policy.now())

    def _apply_view(self, enabled, view, *, recovering=False):
        if view.revision < self._revision:
            return
        self._revision = view.revision
        self._enabled = enabled
        self._retry_at = view.retry_at
        self._last_run = view.last_run
        if recovering and view.started_at is not None:
            self._last_triggered = view.started_at
            self._last_reason = view.trigger

    def _begin(self, command):
        with self._guard:
            if self._closed:
                self._reserved = False
                return
            if not self._recovered:
                self._queued_trigger = command
                return
            self._active = True
            self._last_triggered = command.now
            self._last_reason = command.reason
            self._sequence += 1
            operation = f"run:{self._sequence}"
            self._run_operation = operation
            next_slot = self._next_run
        assert next_slot is not None
        admission = self._effects.submit(EffectRequest(operation, 1, RunUpdate(command.reason, next_slot)))
        if admission is not AdmissionResult.ACCEPTED:
            with self._guard:
                self._reserved = self._active = False
                self._run_operation = None
                self._last_skip_reason = admission.value

    def _refresh_policy(self):
        with self._guard:
            if self._closed or self._policy_operation is not None:
                return
            self._sequence += 1
            operation = f"policy:{self._sequence}"
            self._policy_operation = operation
            recover = not self._recovered
        if self._policy_effects.submit(EffectRequest(operation, 1, ReadPolicy(recover))) is not AdmissionResult.ACCEPTED:
            with self._guard:
                self._policy_operation = None

    def _prune_staging_on_startup(self) -> None:
        try:
            remaining = updates.staging.prune_current_installation_staging()
        except Exception as error:
            self._policy._emit(
                "warning",
                "autoupdate.staging.prune_failed",
                errorType=type(error).__name__,
            )
            return
        if remaining:
            self._policy._emit(
                "warning",
                "autoupdate.staging.prune_incomplete",
                remaining=remaining,
            )

    def _read_policy(self, command: ReadPolicy):
        if command.recover:
            self._prune_staging_on_startup()
        enabled = self._policy._auto_upgrade_enabled()
        view = self._journal.observe(enabled, self._policy.now())
        return UpdateCompleted(enabled, view, recovered=command.recover)

    def _cancel_retries(self):
        view = self._journal.observe(False, self._policy.now())
        with self._guard:
            self._apply_view(False, view)

    def _execute(self, command: RunUpdate):
        reason = command.reason
        enabled = self._policy._auto_upgrade_enabled()
        now = self._policy.now()
        if not enabled:
            skip_reason = updates.AUTOUPGRADE_DISABLED_REASON
            self._policy._emit("warning", "autoupdate.run.skipped", trigger=reason, reason=skip_reason)
            return UpdateCompleted(False, self._journal.observe(False, now), skip_reason=skip_reason)
        try:
            run_id = self._journal.begin(reason, now, command.next_slot)
        except OSError as error:
            view = self._journal.unavailable(now, error)
            if reason == "retry":
                return UpdateCompleted(True, view)
            run_id = None
        else:
            if run_id is None:
                return UpdateCompleted(True, self._journal.observe(True, now))
        exit_code = None
        self._policy._emit("info", "autoupdate.run.started", trigger=reason)
        try:
            exit_code = self._policy._execute(reason, run_id=run_id).returncode
            self._policy._emit(
                "info" if exit_code == 0 else "error", "autoupdate.run.completed", trigger=reason, exitCode=exit_code,
            )
        except Exception as error:
            self._policy._emit("error", "autoupdate.run.failed", trigger=reason, errorType=type(error).__name__)
        enabled = self._policy._auto_upgrade_enabled()
        now = self._policy.now()
        view = (self._journal.observe(enabled, now) if run_id is None else
                self._journal.finish(run_id, now, enabled=enabled, result_missing=exit_code != 0))
        return UpdateCompleted(enabled, view, exit_code)

    def _schedule(self):
        with self._guard:
            if self._closed or not self._started:
                return
            self._scheduler.schedule(
                "calendar", 1, self._policy.calendar_recheck_seconds,
                lambda generation: self._cell.tell(CalendarObserved(self._policy.now())),
            )

    def status(self):
        with self._guard:
            retry_running = self._active and self._last_reason in {"schedule", "retry"}
            retry_at = self._retry_at if self._enabled and not retry_running else None
            next_run = min(self._next_run, retry_at) if self._next_run and retry_at else self._next_run
            return {
                "running": self._started and not self._closed,
                "active": self._active,
                "pending": self._reserved and not self._active,
                "nextRunAt": next_run.isoformat() if next_run else None,
                "retryAt": retry_at.isoformat() if retry_at else None,
                "lastTriggeredAt": self._last_triggered.isoformat() if self._last_triggered else None,
                "lastTrigger": self._last_reason,
                "lastExitCode": self._last_exit_code,
                "autoUpgradeEnabled": self._enabled,
                "lastSkipReason": self._last_skip_reason,
                "lastRun": json.loads(self._last_run),
                "lastError": self._last_error,
            }

    def stop(self, *, timeout=0.25):
        self.stop_incomplete_stage = None
        deadline = time.monotonic() + max(0.0, timeout)
        with self._guard:
            self._closed = True
            if not self._active:
                self._queued_trigger = None
                self._reserved = False
        self._scheduler.cancel("calendar")
        while True:
            snapshot = self._cell.snapshot()
            with self._guard:
                active = self._reserved or self._policy_operation is not None
            if not active and snapshot.queued == snapshot.in_flight == 0:
                break
            if time.monotonic() >= deadline:
                self.stop_incomplete_stage = "queue"
                return False
            time.sleep(0.005)
        for lane in (self._policy_effects, self._effects):
            if not lane.close(max(0.0, deadline - time.monotonic())):
                self.stop_incomplete_stage = "effects"
                return False
        if not self._cell.stop(max(0.0, deadline - time.monotonic())):
            self.stop_incomplete_stage = "runtime"
            return False
        return True
