"""The restore round: decide and start in the background, each on its own (#2518).

One daemon thread runs the round.  What can be slow gets a worker thread of its
own, so it holds up nothing else: the adapters together, the headless Agents
together (they read only this machine's state), and every interactive Agent
alone, because it asks the terminal host.  The round waits for its workers and
for the batch outcome until one shared deadline; what is still under way then
carries on, while the steps behind the round go ahead.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from mobe.core.app.application.shutdown import _RESTORE_THREAD_JOIN_TIMEOUT
from mobe.core.app.composition import DomainCommandError
from mobe.kernel import DaemonStartupPhase, HarnessLaunchSpec, ipc_errors

_RESTORE_POLL_SECONDS = 0.2
RESTORE_ROUND_SECONDS = 65.0
_classify_lock = threading.Lock()


def _restore_key(spec: HarnessLaunchSpec) -> str:
    """The key the harness actor files this launch under."""

    return f"{spec.harness}:{spec.member or spec.name}"


class _RestoreRoundMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    _restore_targets: tuple[HarnessLaunchSpec, ...] = ()
    _restore_settlement_id = ""
    _restore_deadline = 0.0
    _restore_workers: tuple[threading.Thread, ...] = ()
    _release_host: Callable[[], None] | None = None

    def _restore_worker(self, name: str, operation: Callable[[], Any]) -> threading.Thread:
        worker = threading.Thread(target=operation, name=f"mobe-restore-{name}", daemon=True)
        worker.start()
        self._restore_workers = (*self._restore_workers, worker)
        return worker

    def _wait_for_workers(self, workers: list[threading.Thread]) -> None:
        for worker in workers:
            while (
                worker.is_alive()
                and not self.stop_event.is_set()
                and time.monotonic() < self._restore_deadline
            ):
                worker.join(_RESTORE_POLL_SECONDS)

    def _restore_harnesses(self) -> None:
        """Decide each registered Agent: start it or leave it down."""

        from mobe.core.app.terminals.members import hold_host_for_round

        self._release_restore_host()
        self._release_host = hold_host_for_round(self)
        try:
            headless = tuple(spec for spec in self._restore_targets if spec.headless)
            groups = ((headless,) if headless else ()) + tuple(
                (spec,) for spec in self._restore_targets if not spec.headless
            )
            self._wait_for_workers(
                [
                    self._restore_worker(group[0].name, lambda group=group: self._decide_restores(group))
                    for group in groups
                ]
            )
        except BaseException:
            self._release_restore_host()
            raise

    def _release_restore_host(self) -> None:
        """End the round's hold on the host; a daemon that stops leaves the host as it is."""
        release, self._release_host = self._release_host, None
        if release is not None and not self.stop_event.is_set():
            release()

    def _restore_after_the_round(
        self, spec: HarnessLaunchSpec, launch: str, settlement_id: str, wanted: str
    ) -> bool | None:
        """Restore one Agent by itself: True when its start is under way, None when the actor refused.

        The actor refuses one that already runs or starts, or that the round
        still holds.  Only the *launch* with that token is restored.  *wanted*
        says that a "message" or a start "by-hand" asked for it.  A registration
        that did not answer in time may still have been accepted.  It is decided
        as usual, or the Agent would stay held and every later try be refused.
        """

        try:
            if not self._harnesses.register_restore(settlement_id, (spec,)):
                return None
        except (DomainCommandError, TimeoutError) as error:
            if not isinstance(error, TimeoutError) and error.code != ipc_errors.DOMAIN_COMMAND_TIMEOUT:
                raise
        return self._decide_restores((spec,), settlement_id, launch, wanted)

    def _decide_restores(
        self, specs: tuple[HarnessLaunchSpec, ...], settlement_id: str | None = None,
        launch: str | None = None, wanted: str | None = None,
    ) -> bool | None:
        """Decide and deliver; one that cannot be delivered yet goes to the back.

        Says if the actor accepted a start, or None when it accepted nothing.
        A decision is never given up: an undelivered decision would hold its Agent
        forever.  The actor ignores a repeat, and a decision about a target
        somebody else took over.  A daemon that began to stop meanwhile
        delivers none: the next one restores the Agent as before.
        """

        started = None
        delayed: set[str] = set()
        decisions: dict[str, tuple[HarnessLaunchSpec | None, str | None]] = {}
        waiting = deque(specs)
        while waiting and not self.stop_event.is_set():
            spec = waiting.popleft()
            key = _restore_key(spec)
            if key not in decisions:
                decisions[key] = self._restore_decision_or_error(spec, launch, wanted)
            decided, failure = decisions[key]
            if self.stop_event.is_set():
                return None
            try:
                delivered = self._harnesses.decide_restore(
                    settlement_id or self._restore_settlement_id, key, decided, error=failure
                )
            except (DomainCommandError, RuntimeError, TimeoutError) as error:
                waiting.append(spec)
                if key not in delayed:
                    delayed.add(key)
                    self._log(
                        "warn",
                        "daemon",
                        "harness.recovery.decision_delayed",
                        actor=spec.name,
                        errorType=type(error).__name__,
                    )
                self.stop_event.wait(_RESTORE_POLL_SECONDS)
            else:
                if delivered:
                    started = bool(started) or decided is not None
                if decided is None and failure is None and not spec.headless and settlement_id is None:
                    self._retry_for_waiting_message(spec)
        return started

    def _retry_for_waiting_message(self, spec: HarnessLaunchSpec) -> None:
        from mobe.core.app.terminals.members import retry_for_waiting_message

        try:
            retry_for_waiting_message(self, spec)
        except Exception as error:  # noqa: BLE001 - the next message tries again
            self._log(
                "warn", "daemon", "member.terminal.message_start_failed", actor=spec.name,
                errorType=type(error).__name__, error=str(error)[:300],
            )

    def _restore_decision_or_error(
        self, spec: HarnessLaunchSpec, launch: str | None = None, wanted: str | None = None
    ) -> tuple[HarnessLaunchSpec | None, str | None]:
        try:
            decided = self._restore_decision(spec, launch, wanted)
        except Exception as error:  # noqa: BLE001 - one Agent never holds up the rest
            self._log(
                "error",
                "daemon",
                "harness.recovery.decision_failed",
                actor=spec.name,
                errorType=type(error).__name__,
                error=str(error)[:500],
            )
            return None, f"{type(error).__name__}: {error}"[:500]
        if decided is None:
            with _classify_lock:
                self._readiness_expected -= {_restore_key(spec)}
        return decided, None

    def _restore_decision(
        self, spec: HarnessLaunchSpec, launch: str | None = None, wanted: str | None = None
    ) -> HarnessLaunchSpec | None:
        """The launch to start now, or None.

        The row is read again after the terminal host answered: the user may
        have stopped or changed the Agent meanwhile.  With *launch*, a row that
        belongs to another launch by then is left alone.  One that is *wanted*
        is not left alone for being idle.
        """

        from mobe.core.app.terminals.members import launch_resource_token, restore_member

        def row_now(state: Any) -> HarnessLaunchSpec | None:
            row = self._running_row(state, spec)
            if row is not None and launch not in (None, launch_resource_token(state, row)):
                return None
            return row

        state = self.desired_state.load()
        row = row_now(state)
        if row is None or not restore_member(self, state, row):
            return None
        with _classify_lock:
            row = row_now(self.desired_state.load())
            if row is None:
                return None
            self._restore_classifying = True
            asked = {"wanted": wanted} if wanted else {}
            try:
                return next(iter(self._classify_restore_specs((row,), **asked)), None)
            finally:
                self._restore_classifying = False

    @staticmethod
    def _running_row(state: Any, spec: HarnessLaunchSpec) -> HarnessLaunchSpec | None:
        return next(
            (
                item
                for item in state.harnesses
                if item.status == "running" and _restore_key(item) == _restore_key(spec)
            ),
            None,
        )

    def _settle_harness_restore(self) -> None:
        """Wait, within a bound, for the batch outcome: a log line and cleanup.

        Requests do not depend on this.  Agents still starting when the bound
        elapses keep starting; the actor owns them.
        """

        try:
            self._report_restore_outcome()
        finally:
            self._release_restore_host()

    def _report_restore_outcome(self) -> None:
        if not self._restore_targets:
            if not self._restore_settlement_id:
                self._log_restore_summary(0, 0, 0, 0)
            return
        summary = None
        while not self.stop_event.is_set():
            summary = self._harnesses.restore_result(self._restore_settlement_id)
            if summary is not None or time.monotonic() >= self._restore_deadline:
                break
            self.stop_event.wait(_RESTORE_POLL_SECONDS)
        if self.stop_event.is_set():
            return
        self._retire_failed_member_routes()
        if summary is None:
            self._log(
                "warn",
                "daemon",
                "harness.recovery.pending",
                declared=len(self._restore_targets),
                detail="some Agents are still starting; the daemon already serves",
            )
            return
        self._log_restore_summary(
            summary.attempted, summary.restored, summary.failed, summary.deferred
        )

    def _log_restore_summary(
        self, attempted: int, restored: int, failed: int, deferred: int
    ) -> None:
        self._log(
            "info",
            "daemon",
            "harness.recovery.completed",
            attempted=attempted,
            restored=restored,
            failed=failed,
            deferred=deferred,
        )

    def _restore_step(self, operation: Callable[[], Any], phase: DaemonStartupPhase) -> None:
        if self.stop_event.is_set():
            return
        try:
            self._startup_step(operation, phase)
        except Exception as error:  # noqa: BLE001 - the daemon keeps serving
            self._log(
                "error",
                "daemon",
                "daemon.restore.step_failed",
                phase=phase.value,
                errorType=type(error).__name__,
                error=str(error)[:500],
            )

    def _join_restore_thread(self) -> None:
        """Give the restore threads one bounded chance to leave before teardown.

        Absence of a raise is deliberate: they are daemon threads, their loops
        poll `stop_event`, and a restore that outlives this join is the exit
        backstop's case -- holding teardown hostage to it would recreate the
        "process that cannot die" class this codebase keeps meeting.
        """

        deadline = time.monotonic() + _RESTORE_THREAD_JOIN_TIMEOUT
        joined: set[threading.Thread | None] = {None, threading.current_thread()}
        waiting = [self._restore_thread]
        while waiting:
            for thread in waiting:
                if thread not in joined:
                    thread.join(timeout=max(0.0, deadline - time.monotonic()))
                    joined.add(thread)
            waiting = [thread for thread in self._restore_workers if thread not in joined]
