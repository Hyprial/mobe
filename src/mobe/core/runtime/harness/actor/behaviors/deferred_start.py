"""Starts that wait for a dependency instead of failing (#2237).

A start that would replace a running process waits before it takes over: the
old process and its record stay as they are until the dependency is ready
(#2279).
"""

from __future__ import annotations

import uuid
from dataclasses import replace

from mobe.core.runtime.agent.interface import DesiredStateOperation
from mobe.core.runtime.harness.runtime.ports import (
    REPLACEMENT_OVERTAKEN,
    REPLACEMENT_OVERTAKEN_CODE,
    EnsureHarnessCommand,
    HarnessDownloadNeededCommand,
    HarnessReplacementPrepared,
    HarnessStartPreparedCommand,
    PrepareHarnessReplacementCommand,
)
from mobe.kernel import HarnessLaunchSpec, ipc_errors

from ..contracts import _Handover, _launch_spec, _Record, _Replacement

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
        """Settle the caller of a deferred start; the start itself stays due.

        A restored harness still has only the one attempt of its restore.
        """

        self._defer_start(record, error)
        batch_id = record.restore_batch
        correlation_id = record.explicit_correlation_id
        record.single_attempt = record.single_attempt or batch_id is not None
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
        """Whether this ensure ended because its start was deferred."""

        record = self._ended_start(request)
        return record is not None and record.start_deferred


    def _ended_without_dependency(self, request: object) -> bool:
        """Whether repeating this ensure would only repeat its answer."""

        record = self._ended_start(request)
        return record is not None and (
            record.start_deferred or record.failure_reason is not None
        )


    def _ended_start(self, request: object) -> _Record | None:
        payload = getattr(request, "payload", None)
        if not isinstance(payload, EnsureHarnessCommand):
            return None
        record = self._records.get(self._key(payload.spec))
        return None if record is None or record.starting else record


    def _keep_desired_start(
        self, key: str, record: _Record, desired: tuple[HarnessLaunchSpec, ...]
    ) -> bool:
        """Keep retrying after a failed ensure when the harness was wanted before.

        A first start that did not finish leaves no intent, so nothing is kept
        for it and the caller has to start it again.  A row that is ``failed``
        only because of the download of this wait counts as wanted.
        """

        wanted = ("running", "failed") if record.download_mark else ("running",)
        for spec in desired:
            if spec.status in wanted and self._key(spec) == key:
                record.spec = replace(spec, status="running")
                record.restart_after = self._clock() + _DEFERRED_START_RETRY_SECONDS
                self._records[key] = record
                return True
        return False


    def _on_download_needed(self, command: HarnessDownloadNeededCommand) -> None:
        """Store that the waiting harnesses did not come back, then allow the download.

        A daemon that ends before their start did leaves them ``failed``, so
        the next one neither starts them nor downloads for them.  Everything
        that waits for the same download is marked together, whoever asks: a
        harness that is still queued has the same fate.  A running process that
        is to be replaced does not wait and keeps its row.
        """

        if not self._asks_for_download(command):
            self._answer_download(command, False)
            return
        asking = self._records.get(command.harness_id)
        waiting = () if self._desired_state is None else tuple(
            (key, other)
            for key, other in self._records.items()
            if (other.spec.harness, other.spec.headless)
            == (command.spec.harness, command.spec.headless)
            and other.process is None
            and (other.starting or other.start_deferred or other.restore_batch is not None)
            and (
                other.download_mark is None
                or (other is asking and other.attempt_kind == "explicit")
            )
        )
        if not waiting:
            self._answer_download(command, True)
            return
        targets = tuple((key, item.incarnation) for key, item in waiting)
        self._announce_download_marks(targets, coming=True)
        if not self._persist_desired(
            DesiredStateOperation.MARK_HARNESSES_FAILED,
            command,
            (
                tuple((item.spec.harness, item.spec.name, item.spec.member) for _, item in waiting),
                command.reason,
            ),
            context=("download_mark", command, targets),
        ):
            self._on_download_mark_refused(command, targets)


    def _announce_download_marks(
        self, targets: tuple[tuple[str, str], ...], *, coming: bool
    ) -> None:
        """Publish the marks before they are stored.

        Whoever reads a ``failed`` row can then always tell that its harness
        only waits.
        """

        for key, incarnation in targets:
            record = self._records.get(key)
            if record is not None and record.incarnation == incarnation:
                record.download_mark_coming = coming
        self._publish()


    def _on_download_mark_refused(
        self, command: HarnessDownloadNeededCommand, targets: tuple[tuple[str, str], ...]
    ) -> None:
        self._announce_download_marks(targets, coming=False)
        self._answer_download(command, False)


    def _on_download_marked(
        self,
        command: HarnessDownloadNeededCommand,
        waiting: tuple[tuple[str, str], ...],
        outcomes: tuple[tuple[str, bool] | None, ...],
    ) -> None:
        """Remember the marks of harnesses that were wanted, and answer the start."""

        for (key, incarnation), outcome in zip(waiting, outcomes, strict=True):
            record = self._records.get(key)
            if record is None or record.incarnation != incarnation or outcome is None:
                continue
            token, was_running = outcome
            if was_running or record.download_mark is not None:
                record.download_mark = token
        self._announce_download_marks(waiting, coming=False)
        self._answer_download(command, self._asks_for_download(command))


    def _asks_for_download(self, command: HarnessDownloadNeededCommand) -> bool:
        """Whether the start or the replacement that asked is still wanted."""

        if self._closing:
            return False
        if command.following:
            return self._runs(self._records.get(command.harness_id))
        replacement = self._replacements.get(command.harness_id)
        if replacement is not None and replacement.preparation_id == command.start_id:
            return True
        record = self._records.get(command.harness_id)
        return (
            record is not None
            and record.starting
            and record.attempt_correlation_id == command.start_id
        )


    def _answer_download(self, command: HarnessDownloadNeededCommand, allowed: bool) -> None:
        if self._io is not None:
            self._io.answer_download(command.start_id, allowed)


    def _take_back_download_mark(self, key: str, record: _Record) -> None:
        """Store a marked harness that runs as ``running`` again; repeated until settled."""

        if record.download_mark is None or record.download_mark_leaving:
            return
        spec = record.spec
        target = (spec.harness, spec.name, spec.member, record.download_mark)
        record.download_mark_leaving = self._persist_desired(
            DesiredStateOperation.MARK_HARNESS_RUNNING,
            target,
            target,
            context=("download_mark_back", key, record.incarnation, record.download_mark),
        )


    def _on_download_mark_taken_back(
        self, mark: tuple[str, str, str], *, settled: bool
    ) -> None:
        key, incarnation, token = mark
        record = self._records.get(key)
        if record is None or record.incarnation != incarnation:
            return
        record.download_mark_leaving = False
        if settled and record.download_mark == token:
            record.download_mark = None


    def _init_replacements(self) -> None:
        self._replacements: dict[str, _Replacement] = {}
        self._ended_replacements: set[str] = set()
        self._handovers: dict[str, _Handover] = {}


    def _may_hand_over(self, key: str, replaces: str | None) -> bool:
        """Whether a command may still act for the replacement it belongs to."""

        if replaces is None:
            return True
        handover = self._handovers.get(key)
        if handover is None or handover.token != replaces or self._closing:
            return False
        record = self._records.get(key)
        return handover.begun or (
            self._runs(record) and record.generation == handover.generation
        )


    def _begin_handover(self, key: str, replaces: str | None) -> None:
        handover = self._handovers.get(key)
        if handover is not None and handover.token == replaces:
            self._handovers[key] = replace(handover, begun=True)


    def _refuse_handover(self, request: object, provenance: object) -> None:
        """End an ensure that came too late, and undo what it has stored.

        It takes no custody of the harness: whoever overtook it may be at work.
        """

        correlation_id = f"{request.correlation_id}:io:{uuid.uuid4().hex}"
        self._lifecycle_pending[correlation_id] = (request, provenance)
        self._ended_replacements.add(correlation_id)
        self._reject_correlation(
            correlation_id, REPLACEMENT_OVERTAKEN_CODE, REPLACEMENT_OVERTAKEN
        )


    @staticmethod
    def _runs(record: _Record | None) -> bool:
        return (
            record is not None
            and record.process is not None
            and record.process.running
            and not record.starting
        )


    def _on_prepare_replacement(self, command: PrepareHarnessReplacementCommand) -> None:
        """Prepare a replacement whose start is a separate, later command."""

        spec = _launch_spec(command.spec)
        key = self._key(spec)
        if self._reject_harness_owner(command, key, spec.name):
            return
        self._supersede_replacement(key)
        record = self._records.get(key)
        if record is not None:
            self._harvest_automatic_start(key, record)
        assert self._io is not None
        if command.restart and key in self._lifecycle_effect_resources:
            self._reject_correlation(
                command.correlation_id, REPLACEMENT_OVERTAKEN_CODE, REPLACEMENT_OVERTAKEN
            )
            return
        if (
            not self._runs(record)
            or key in self._lifecycle_effect_resources
            or (record.spec == spec and not command.restart)
            or not self._io.prepares_starts
        ):
            self._emit_event(
                HarnessReplacementPrepared(
                    command.correlation_id, self._handler_generation, self._version, key
                )
            )
            return
        self._prepare_replacement(
            key, record, spec, command.correlation_id, lifecycle=False, launch=False,
            wait_for_download=command.wait_for_download,
        )


    def _prepare_replacement(
        self,
        key: str,
        record: _Record,
        spec: HarnessLaunchSpec,
        correlation_id: str,
        *,
        lifecycle: bool,
        launch: bool,
        wait_for_download: bool = True,
    ) -> None:
        """Prepare the dependency of ``spec``; ``record`` is not touched."""

        if self._start_admission_full():
            self._reject_correlation(
                correlation_id, ipc_errors.PORT_OVERLOADED, "start admission is full"
            )
            return
        replacement = _Replacement(
            spec, correlation_id, f"harness:prepare:{uuid.uuid4().hex}",
            record.generation, lifecycle, launch,
        )
        self._replacements[key] = replacement
        self._start_inflight[replacement.preparation_id] = spec.member or spec.name
        io = self._io
        wait_seconds = self._explicit_prepare_wait() if wait_for_download else 0.0
        assert io is not None
        io.call(
            replacement.preparation_id, replacement.generation, self._version,
            lambda: io.prepare(
                replacement.preparation_id, key, replacement.generation, spec, wait_seconds
            ),
        )
        if lifecycle:
            self._mark_lifecycle_native_admitted(correlation_id)
        self._arm_start_timer(
            key, replacement.generation, replacement.preparation_id, self._version
        )


    def _on_replacement_prepared(
        self, preparation_id: str, error: BaseException | None
    ) -> bool:
        """Settle a finished preparation; whether ``preparation_id`` was one.

        When it belongs to no replacement any more, it changes nothing.
        """

        if self._start_inflight.pop(preparation_id, None) is None:
            return False
        key = self._replacement_key(preparation_id)
        if key is not None:
            self._settle_replacement(key, error)
        return True


    def _settle_replacement(self, key: str, error: BaseException | None) -> None:
        """Hand the record over, or leave it alone when the preparation failed."""

        replacement = self._replacements[key]
        record = self._records.get(key)
        if error is not None:
            self._end_replacement(
                key,
                ipc_errors.HARNESS_START_FAILED,
                getattr(error, "first_start_message", None) or str(error),
            )
            return
        if not self._runs(record) or record.generation != replacement.generation:
            self._end_exited_replacement(key)
            return
        self._forget_replacement(key)
        if not replacement.launch:
            handover = _Handover(f"{key}@{uuid.uuid4().hex}", record.generation)
            self._handovers[key] = handover
            self._emit_event(
                HarnessReplacementPrepared(
                    replacement.correlation_id,
                    self._handler_generation, self._version, key, handover.token,
                )
            )
            return
        self._start_explicitly(
            key, record, replacement.spec, replacement.correlation_id,
            lifecycle=replacement.lifecycle, prepared=True,
        )
        if replacement.lifecycle:
            self._track_lifecycle_launch(key, replacement.correlation_id)


    def _replacement_key(self, preparation_id: str) -> str | None:
        return next(
            (
                key
                for key, replacement in self._replacements.items()
                if replacement.preparation_id == preparation_id
            ),
            None,
        )


    def _forget_replacement(self, key: str) -> _Replacement | None:
        replacement = self._replacements.pop(key, None)
        if replacement is not None:
            self._cancel_start_timer(key, replacement.generation)
        return replacement


    def _end_replacement(self, key: str, code: str, detail: str) -> None:
        """Answer the caller of a replacement that will not take place.

        Its lifecycle effect ends with this answer: a repetition would only
        wait again, or undo the command that ended it.
        """

        replacement = self._forget_replacement(key)
        if replacement is None:
            return
        if replacement.lifecycle:
            self._ended_replacements.add(replacement.correlation_id)
        self._reject_correlation(replacement.correlation_id, code, detail)


    def _supersede_replacement(self, key: str, replaces: str | None = None) -> None:
        """A command takes over ``key``; only its own credential survives that."""

        handover = self._handovers.get(key)
        if handover is not None and handover.token != replaces:
            del self._handovers[key]
        self._end_replacement(
            key, "HARNESS_START_SUPERSEDED", "harness start superseded by a newer command"
        )


    def _end_exited_replacement(self, key: str) -> None:
        self._end_replacement(
            key,
            ipc_errors.HARNESS_START_FAILED,
            f"{key} exited while its replacement was being prepared; start it again",
        )


    def _expire_replacement(self, preparation_id: str) -> bool:
        key = self._replacement_key(preparation_id)
        if key is None:
            return False
        self._end_replacement(
            key,
            ipc_errors.HARNESS_START_TIMEOUT,
            "harness start was not prepared within "
            f"{self._start_timeout_seconds:g}s",
        )
        return True
