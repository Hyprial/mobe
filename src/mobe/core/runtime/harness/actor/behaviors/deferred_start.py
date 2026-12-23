"""Starts that wait for a dependency instead of failing (#2237)."""

from __future__ import annotations

import uuid

from mobe.core.runtime.harness.runtime.ports import (
    EnsureHarnessCommand,
    HarnessStartPreparedCommand,
)
from mobe.kernel import HarnessLaunchSpec, ipc_errors

from ..contracts import _Record

_EXPLICIT_PREPARE_WAIT_SECONDS = 50.0
_EXPLICIT_PREPARE_WAIT_SHARE = 5 / 6
_DEFERRED_START_RETRY_SECONDS = 2.0


def _start_was_deferred(error: BaseException) -> bool:
    """The launcher did not begin: a dependency is still being prepared (#2237)."""

    return bool(getattr(error, "start_deferred", False))


class _DeferredStartBehavior:
    """Start time, settlement and retry of a start whose dependency is not ready."""

    def _explicit_prepare_wait(self) -> float:
        """How long an explicit start waits for a dependency; below its own timer.

        A lifecycle start also has the operation deadline, which this wait uses
        up as well: after a wait of 50 s about 20 s of its 70 s remain for the
        launch.
        """

        if self._start_timeout_seconds <= 0:
            return _EXPLICIT_PREPARE_WAIT_SECONDS
        return min(
            _EXPLICIT_PREPARE_WAIT_SECONDS,
            self._start_timeout_seconds * _EXPLICIT_PREPARE_WAIT_SHARE,
        )


    def _on_start_prepared(self, event: HarnessStartPreparedCommand) -> None:
        """Restart the start timer once the wait for its dependency is over.

        The timer is only the start's own limit.  The deadline of a lifecycle
        operation keeps running and may end the start earlier.
        """

        record = self._records.get(event.harness_id)
        if (
            record is None
            or record.generation != event.generation
            or record.attempt_correlation_id != event.correlation_id
            or not record.starting
            or (event.harness_id, event.generation) not in self._timers
        ):
            return
        self._cancel_start_timer(event.harness_id, event.generation)
        self._arm_start_timer(
            event.harness_id, event.generation, event.correlation_id, event.version
        )


    def _defer_start(self, record: _Record, error: BaseException) -> None:
        """Keep the harness wanted and let reconcile try again shortly.

        Nothing was launched, so nothing is counted, alarmed or persisted.
        ``deferred_start`` names this wait: the attempts reconcile makes keep
        it, the next explicit start gets a new one.
        """

        record.last_error = str(error)
        record.start_deferred = True
        record.deferred_start = record.deferred_start or uuid.uuid4().hex
        record.first_start_error = getattr(error, "first_start_message", None)
        record.restart_after = self._clock() + _DEFERRED_START_RETRY_SECONDS


    def _settle_deferred_start(
        self, key: str, record: _Record, error: BaseException
    ) -> None:
        """Settle the caller of a deferred start; the start itself stays due."""

        self._defer_start(record, error)
        batch_id = record.restore_batch
        correlation_id = record.explicit_correlation_id
        record.restore_batch = None
        record.explicit_correlation_id = None
        if correlation_id is not None:
            self._report_readiness(key, "deferred")
            self._reject_correlation(
                correlation_id,
                ipc_errors.HARNESS_START_FAILED,
                str(error),
                deferred_start=record.deferred_start,
            )
        if batch_id is not None:
            self._settle_deferred_restore_target(key, batch_id)
            self._admit_restore_starts(batch_id)


    def _awaits_dependency(self, request: object) -> bool:
        """Whether this ensure ended because its start was deferred.

        Repeating the whole ensure would only repeat the wait, so the caller
        gets its answer after the first one.
        """

        payload = getattr(request, "payload", None)
        if not isinstance(payload, EnsureHarnessCommand):
            return False
        record = self._records.get(self._key(payload.spec))
        return record is not None and record.start_deferred and not record.starting


    def _keep_desired_start(
        self, key: str, record: _Record, desired: tuple[HarnessLaunchSpec, ...]
    ) -> bool:
        """Keep retrying after a failed ensure when the harness was wanted before.

        A first start that did not finish leaves no intent, so nothing is kept
        for it and the caller has to start it again.
        """

        for spec in desired:
            if spec.status == "running" and self._key(spec) == key:
                record.spec = spec
                record.restart_after = self._clock() + _DEFERRED_START_RETRY_SECONDS
                self._records[key] = record
                return True
        return False
