"""Registered restore: every target is known before any of them starts.

A daemon registers the Agents that ran before it went down and serves requests
at once; it decides about each Agent later, off its serving path. Until that
decision the target is *held*: visible as starting, skipped by reconcile, and
owned by exactly one restore batch.

``_restore_starts`` maps the correlation of every restore start to its target
until the start's process is adopted or its late cleanup completes. A caller
timeout does not end that custody, so an explicit start meanwhile is refused
instead of launching a second process.

``_start_threads`` holds, in submission order, the starts whose launcher call has
not returned. The threads take them in that order, so the first ones hold a
thread and the rest wait for one. Admission counts those, not ``starting``
records: a timed-out start that never returns still has its thread, and
admitting past it would time out a harness nothing contacted.

A restore start gets three times the limit of any other start. After a boot all
Agents start at once on a busy machine, and a failed restore is final until a
person acts. The longer limit holds up nobody: a slot is free when the launcher
call returns, not when the limit is reached.
"""

from __future__ import annotations

from mobe.core.runtime.harness.runtime.ports import HarnessMutationCompleted
from mobe.core.runtime.ports import (
    DecideHarnessRestoreCommand,
    HarnessRestoreRegistered,
    RegisterHarnessRestoreCommand,
)
from mobe.kernel import ipc_errors

from ..contracts import _launch_spec, _Record

_RESTORE_LIMIT_FACTOR = 3


class _RestoreBehavior:
    """Hold, release and drop restore targets; report a full start lane."""

    def _init_restore_tracking(self) -> None:
        self._restore_starts: dict[str, str] = {}
        self._start_threads: dict[str, str] = {}
        self._reported_stuck_starts: tuple[tuple[str, ...], tuple[str, ...]] | None = None

    def _start_limit(self, kind: str) -> float:
        """Seconds a start of that kind may take; 0 means no limit."""
        return self._start_timeout_seconds * (_RESTORE_LIMIT_FACTOR if kind == "restore" else 1)

    def _on_register_restore(self, command: RegisterHarnessRestoreCommand) -> None:
        keys: tuple[str, ...] = ()
        if self._cached_restore_result(command.settlement_id) is None:
            keys = self._enroll_restore(
                command.settlement_id,
                tuple(_launch_spec(spec) for spec in command.specs),
                hold=True,
            )
        self._publish()
        self._emit_event(
            HarnessRestoreRegistered(
                command.correlation_id, self._handler_generation, self._version, keys
            )
        )

    def _on_decide_restore(self, command: DecideHarnessRestoreCommand) -> None:
        key = command.harness_id
        record = self._records.get(key)
        batch_id = record.restore_batch if record is not None else None
        batch = self._restore_batches.get(batch_id) if batch_id is not None else None
        decided = (
            batch is not None
            and batch.correlation_id == command.settlement_id
            and key in batch.held
        )
        if decided:
            if command.error is not None:
                batch.held.discard(key)
                self._record_failure(key, record, command.error)
                self._finish_start_attempt(key, record, False, RuntimeError(command.error))
                self._publish()
            elif command.spec is None:
                self._withdraw_restore(key)
            else:
                record.spec = _launch_spec(command.spec)
                batch.held.discard(key)
                batch.queued.append(key)
                self._admit_restore_starts(batch_id)
        self._emit_event(
            HarnessMutationCompleted(
                command.correlation_id,
                self._handler_generation,
                self._version,
                key,
                decided,
            )
        )

    def _enrollable(self, key: str) -> bool:
        """A target somebody already runs or starts is not restored again.

        A start outlives its record's ``starting`` flag, and the record itself:
        a caller timeout or a removal does not end the launcher call.
        """
        if self._start_unfinished(key):
            return False
        record = self._records.get(key)
        return record is None or not (
            record.starting
            or record.restore_batch is not None
            or record.explicit_correlation_id is not None
            or (record.process is not None and record.process.running)
        )

    def _reject_restoring_start(self, command, key: str) -> bool:
        stopped_midway = key not in self._records and self._start_unfinished(key)
        if key not in self._restore_starts.values() and not stopped_midway:
            return False
        self._reject(
            command,
            ipc_errors.HARNESS_LIFECYCLE_IN_PROGRESS,
            (f"The last start of {key} has not finished stopping. The Agent is not broken; "
             "try again in a few minutes" if stopped_midway
             else f"{key} is still starting after the daemon restart"),
        )
        return True

    def _withdraw_restore(self, key: str) -> bool:
        """Drop a target no start was admitted for; its batch settles once."""
        record = self._records.get(key)
        if record is None or record.restore_batch is None or record.starting:
            return False
        self._records.pop(key)
        self._end_restore_claim(key, record)
        return True

    def _end_restore_claim(self, key: str, record: _Record) -> None:
        batch_id = record.restore_batch
        if batch_id is None:
            return
        record.restore_batch = None
        self._settle_deferred_restore_target(key, batch_id)

    def _fail_registered_restore(
        self, batch_id: str, key: str, code: str, detail: str
    ) -> None:
        """A failed status that was not saved concerns this target alone."""

        if self._logger is not None:
            self._logger(
                "warn",
                "daemon",
                "harness.restore.failure_not_saved",
                harness=key,
                errorCode=code,
                detail=detail[:500],
            )
        self._report_readiness(key, "failed")
        self._settle_restore_key(batch_id, key, success=False)

    def _start_thread_freed(self, correlation: str) -> None:
        self._start_threads.pop(correlation, None)

    def _admit_waiting_restores(self) -> None:
        for batch_id in tuple(self._restore_batches):
            self._admit_restore_starts(batch_id)

    def _report_stuck_starts(self) -> None:
        """Log once when given-up starts hold every start thread and others wait.

        Only a daemon restart frees such a thread, so the log names both sides.
        """
        width = self._start_admission_width
        starts = tuple(self._start_threads.items())
        waiting = tuple(key for _correlation, key in starts[width:]) + tuple(
            key
            for batch_id, batch in self._restore_batches.items()
            for key in batch.queued
            if key in self._records and self._records[key].restore_batch == batch_id
        )
        if (
            len(starts) < width
            or not waiting
            or any(self._start_awaited(*start) for start in starts[:width])
        ):
            self._reported_stuck_starts = None
            return
        report = (tuple(key for _correlation, key in starts[:width]), waiting)
        if report == self._reported_stuck_starts or self._logger is None:
            return
        self._reported_stuck_starts = report
        self._logger(
            "warn",
            "daemon",
            "harness.start.threads_stuck",
            holding=list(report[0]),
            waiting=list(waiting),
        )

    def _start_awaited(self, correlation: str, key: str) -> bool:
        record = self._records.get(key)
        return (
            record is not None
            and record.starting
            and record.attempt_correlation_id == correlation
        )
