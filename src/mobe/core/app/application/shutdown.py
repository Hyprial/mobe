# Logout can spend up to 15s on the single native close before returning to bootstrap.
# Decision notes (service grant exposing side, 2026-11-26):
# - The service admission cadence is closed right after the forwarding
#   reconcile cadence and before the sidecar: it pushes to that sidecar, so
#   it must be drained while the sidecar is still up, and it must not outlive
#   the scheduler it can be offered ticks from.
"""Daemon shutdown authority: budgeted close steps, signal handling, exit backstop and stall traces."""

from __future__ import annotations
import os
import signal
import sys
import threading
from collections.abc import Callable
from contextlib import suppress
from types import FrameType, SimpleNamespace
from typing import Any
from mobe.core.edge.adapters.transport.transport import (
    KeySpace,
)
from mobe.core.app.bootstrap.exit_independence import (
    EXIT_CLEAN,
    exit_guards_wanted,
    finish_shutdown,
    process_exit_owned,
)
from mobe.core.app.processes.shutdown_stall  import (
    dump_live_threads,
    guarantee_exit,
    live_thread_summary,
    stall_dump_path,
)
from mobe.kernel import (
    DAEMON_CLOSE_BUDGET_SECONDS,
    DAEMON_CLOSE_STEP_BUDGETS,
    DAEMON_EXIT_BACKSTOP_SECONDS,
    TURN_HOOK_CLOSE_TIMEOUT_SECONDS,
)
from mobe.core.app.application.messaging.subscription import close_agent_directory
from mobe.core.app.shutdown.close_budget import _CLOSE_UNBUDGETED_STEPS
from mobe.core.app.shutdown.steps import (
    ShutdownCloseSteps,
    close_harnesses_before_agent_domains,
    close_result,
    close_shutdown_tail,
    finish_login_refresh,
    halt_harness_starts,
    settle_login_refresh,
    shutdown_tail_trace,
    stop_mailbox_worker,
)
from mobe.core.app.application.onboarding.lifecycle.stop_reason import STOP_LOGOUT
from mobe.core.app.configuration.identity import (
    classify_target_identity,
)
from mobe.kernel import (
    TARGET_KIND_HOST,
)

_LOGOUT_TRANSPORT_TIMEOUT = 15.0
_CLOSE_BUDGET_SECONDS = DAEMON_CLOSE_BUDGET_SECONDS

_CLOSE_STEP_BUDGETS = DAEMON_CLOSE_STEP_BUDGETS

_EXIT_BACKSTOP_SECONDS = DAEMON_EXIT_BACKSTOP_SECONDS

_TURN_HOOK_CLOSE_TIMEOUT = TURN_HOOK_CLOSE_TIMEOUT_SECONDS

__all__ = ["_CLOSE_UNBUDGETED_STEPS"]

_EXIT_CODE_STUCK = 75

_RESTORE_THREAD_JOIN_TIMEOUT = 2.0

class _StopRequestTrace:
    """One diagnostic observation, with no stop policy or application reference."""

    def __init__(self) -> None:
        self.last: tuple[str, int | None] | None = None

    def request(
        self, event: threading.Event, source: str, signal_number: int | None = None
    ) -> None:
        # One immutable assignment keeps source/signal coherent. This is the
        # most recently observed request, not a cross-thread causality claim.
        self.last = (source, signal_number)
        event.set()

    def bind(self, event: threading.Event, source: str) -> Callable[[], None]:
        # Keep the same Event identity the old bound event.set callback held;
        # retaining this recorder must not keep a whole application alive.
        return lambda: self.request(event, source)


class _ShutdownMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    @property
    def stop_policy(self) -> Any:
        from mobe.core.app.application.onboarding.lifecycle.stop_reason import StopFlags

        flags = self.__dict__.get("_stop_flags")
        return flags if flags is not None else self.__dict__.setdefault("_stop_flags", StopFlags())

    @property
    def stop_reason(self) -> str:
        """Why ``run`` returned: ``logout`` only if no other stop was requested."""

        return self.stop_policy.reason

    def _finish_shutdown_and_leave(
        self, previous_handlers: Any, *, owned: bool | None = None,
        failed: bool = False, close_incomplete: bool = False,
    ) -> tuple[BaseException, ...]:
        """Discharge the last obligations, record who is still here, then go.

        Allen's ruling, 2026-08-30: **mobe's graceful exit must not be built on
        anyone else's.** Once our own teardown is done, end the process rather
        than returning and letting the interpreter join threads belonging to
        dependencies -- `websockets` refuses daemon threads on purpose so that
        open connections are not "terminated brutally", `anyio`'s selector
        joins without a timeout from an atexit hook, and the HTTP client that
        `mcp` pulls in transitively starts two websocket threads that never set
        `daemon` at all. Only the first is a deliberate tradeoff, but the
        remedy does not depend on which: our departure stops being their
        decision.

        (That third library is named indirectly on purpose. It is retired from
        this codebase's own surface, and the retirement gate scans product
        source for its name as a plain substring -- so naming it here, even to
        explain a shutdown hazard it still creates through `mcp`, would read as
        resurrecting it. `tests/test_exit_independence.py` names it.)

        ⚠️ The exit belongs exactly here and nowhere else. Earlier drops work
        we owe. Later is the region those threads live in, and that region is
        not ours to wait in.

        🔑 `live_thread_summary` is taken **before** leaving, and it is not
        decoration. Once this lands, the backstop stops firing, every visible
        symptom of the leak disappears, and the leak itself is untouched -- we
        merely outrun it. Without this record the next reader would have no way
        to tell "fixed" from "no longer observable", and a fix that deletes the
        observation of whether the problem persists cannot report its own
        relapse. The list getting *shorter* is the success metric; the list
        staying the same means only that we are faster than it now.

        An embedded daemon owes the same teardown but never exits here.
        For a deliberate stop, close failure is a diagnostic, not a failing
        process status. A startup or serving failure still exits nonzero.
        """

        if owned is None:
            owned = process_exit_owned(self)

        log_trace = shutdown_tail_trace(self)

        def record_departure() -> None:
            log_trace(
                "info",
                "daemon.exiting",
                nodeId=self.node_id,
                owned=owned,
                threads=list(live_thread_summary()),
            )

        def flush_records() -> None:
            """Last step, and it has to be last -- `os._exit` drops buffers.

            ⚠️ Added because the dependency was invisible. The departure record
            survives today only because `Logger._append` writes with a raw
            `os.write`, so nothing of ours is sitting in a Python buffer when
            the process ends. That is true, and nothing said it: the steps
            tuple read as though flushing had been considered and found
            unnecessary, when in fact it had been considered *in the docstring*
            and then not expressed here. Whoever adds a buffered writer above
            would be relying on a property this code never claimed.

            So the guarantee becomes explicit rather than inherited. The std
            streams are what a future step is most likely to reach for, and
            flushing them costs nothing on a path that is about to end.
            """

            for stream in (sys.stdout, sys.stderr):
                try:
                    stream.flush()
                except BaseException:  # noqa: BLE001 - never block the exit
                    pass

        tail_incomplete = False

        def attempt(operation: Callable[[], None], resource: str) -> None:
            nonlocal tail_incomplete
            try:
                operation()
            except BaseException as error:
                tail_incomplete = True
                log_trace(
                    "warn", "daemon.close.failed", resource=resource,
                    errorType=type(error).__name__, error=str(error)[:500],
                )
                raise

        def report_incomplete() -> None:
            if close_incomplete or tail_incomplete:
                log_trace("warn", "daemon.close.incomplete", detail="close incomplete")

        def leave(code: int) -> None:
            if code != EXIT_CLEAN and not failed and exit_guards_wanted(self) and self.stop_policy.deliberate:
                self._exit_process(EXIT_CLEAN)
            elif owned:
                self._exit_process(code)

        return finish_shutdown(
            steps=(
                lambda: attempt(self._close_home_lease, "home-lease"),
                lambda: attempt(lambda: self._restore_signal_handlers(previous_handlers), "signals"),
                lambda: attempt(record_departure, "departure-record"),
                report_incomplete,
                flush_records,
            ),
            exit_process=leave,
            failed=failed or close_incomplete,
        )

    def _close_home_lease(self) -> None:
        if not self._home_guard.close(dict(_CLOSE_STEP_BUDGETS)["home-lease"]):
            raise RuntimeError("home lease authority did not release before deadline")

    def _arm_exit_backstop(self, seconds: float | None = None) -> None:
        """Bound close hangs as well as the final interpreter shutdown.

        run() first arms the teardown budget before _close(), then replaces
        it with the shorter exit grace before final cleanup. CPython will not exit
        until it has joined every non-daemon thread, and a thread parked in a
        `queue.get()` with no sentinel is never coming back -- so the process
        stays alive holding nothing, and its connector fleet, still attached to
        its open pipes, stays alive with it.

        That is not a tidy leak. Those orphans outlive the daemon that wanted
        them, keep serving actors nobody is coordinating, and stall the *next*
        daemon's start on resources they still hold -- which is how one hung
        exit turned into a bus that could not come back without killing 134
        processes by hand (2026-08-29).

        A daemon that has released its identity has no business voting on
        whether the process continues, so this stops asking. `os._exit` skips
        interpreter shutdown entirely, which is exactly the part that hangs.

        The thread is itself a daemon thread, so arming this can never be what
        keeps the process alive; and if a clean exit happens first, the timer
        dies with the interpreter and nothing is forced.

        ⚠️ This is a backstop, not the fix. Threads that cannot be joined are
        still a defect and are still worth repairing one by one. The value of
        this is that it holds for the thread nobody has written yet.
        """

        if not exit_guards_wanted(self):
            # Embedded in somebody else's interpreter; their exit is theirs.
            return

        budget = _EXIT_BACKSTOP_SECONDS if seconds is None else max(0.0, seconds)
        lock = getattr(self, "_exit_backstop_lock", None)
        if lock is None:
            lock = self._exit_backstop_lock = threading.Lock()
        with lock:
            previous = getattr(self, "_exit_backstop_cancel", None)
            if previous is not None:
                previous.set()
            cancel = self._exit_backstop_cancel = threading.Event()

        def _force_exit() -> None:
            if cancel.wait(budget):
                return
            # Expiry commits only if this is still the active timer. A later
            # arm replaces a pending deadline, not an already committed exit.
            with lock:
                if self._exit_backstop_cancel is not cancel or cancel.is_set():
                    return
            # Reached when close or interpreter shutdown is still parked --
            # the state nobody has managed to observe, because by the time an
            # operator looks the process is gone or the machine was restarted.
            # So the evidence is taken here, on the way out.  Without it every
            # forced exit produces the same line, saying that the process did
            # not leave and never which thread kept it: a year of those logs
            # would not narrow the search by one thread.
            guarantee_exit(_EXIT_CODE_STUCK)
            threads: list[str] = []
            with suppress(BaseException):
                threads = list(live_thread_summary())
            # Named in the record on purpose. A dump nobody can locate is the
            # same as no dump, and this one used to land in the daemon's
            # per-launch stderr capture -- which the restart that follows the
            # stall replaces within seconds.
            #
            # ⚠️ Resolved defensively for the same reason the inventory above
            # is: everything in this function is diagnostics running on the
            # shutdown path, and a diagnostic that raises here would stop the
            # forced exit -- turning the thing that guarantees departure into
            # one more reason to stay. That is not theoretical; an earlier
            # revision resolved this eagerly and a caller without `state_dir`
            # left the backstop silently never firing.
            dump_path = None
            with suppress(BaseException):
                dump_path = stall_dump_path(self.state_dir)
            with suppress(BaseException):
                self._log_trace(
                    "warn", "daemon.exit.forced",
                    afterSeconds=budget,
                    threads=threads,
                    stackDump=str(dump_path) if dump_path is not None else None,
                    detail=(
                        "shutdown deadline expired but the process did not exit; forcing "
                        "so the connector fleet is not orphaned"
                    ),
                )
            dump_live_threads(path=dump_path)
            with suppress(BaseException):
                sys.stderr.flush()
            os._exit(_EXIT_CODE_STUCK)

        threading.Thread(
            target=_force_exit,
            name="daemon-exit-backstop",
            daemon=True,
        ).start()

    def _close(self, *, final: bool = False) -> tuple[BaseException, ...]:
        """Shut down, saying which resource is being closed and what failed.

        The previous version collected exceptions into a list and surfaced
        them once as ``ExceptionGroup("daemon shutdown failed", errors)`` --
        so an operator learned that two things failed and never which two.
        Worse, that shape cannot report the failure that actually matters
        here: a close that HANGS never raises, so it contributes nothing to
        the list and leaves no trace at all. The log went quiet and the
        process stayed alive, which reads as "still starting" when it is in
        fact "never finished stopping" -- and those two need opposite
        remedies.

        So each step announces itself before running and confirms after.
        A hang is then visible as a `begin` with no matching `end`, which is
        the only way a blocking close can be seen from outside.

        In retry mode, a failed dependency raises at its boundary so callers
        can retry without dismantling resources that the dependency may still
        need. In final mode, the same failure is recorded and later independent
        steps continue, allowing the exit path to reach its final cleanup.

        The dispatch runtime reports an incomplete drain by raising. Its
        successful stop returns None, and an explicit False also fails close.
        """

        close_steps = ShutdownCloseSteps(
            self._log_trace, final=final,
            completed=getattr(self, "_shutdown_completed_steps", None),
        )
        # Armed before the first step, because the backstop covers *this*
        # function hanging, and anything armed later would sit behind the very
        # hang it exists to explain.  It complements the per-resource trace
        # below rather than duplicating it: a `begin` with no `end` names the
        # door that did not open, the dump names who is standing behind it.
        #
        self._arm_shutdown_stall_dump_if_owned()

        def attempt(
            operation: Callable[[], Any], resource: str, *, preserve_dependencies: bool = False
        ) -> bool:
            return close_steps.run(
                operation,
                resource,
                preserve_dependencies=preserve_dependencies,
            )

        attempt(lambda: halt_harness_starts(self), "harness-starts")
        if (subscriptions := getattr(self, "_subscriptions", None)) is not None:
            attempt(subscriptions.seal, "subscriptions", preserve_dependencies=True)

        if final:
            attempt(lambda: settle_login_refresh(self, 0.0), "login-refresh")
        # From here on a missing user transport is teardown, not configuration:
        # workflow alerts drained during shutdown retry after restart.
        self._user_delivery_settled = False
        for field, label in (("_direct_messages", "direct-user-endpoint"),
                             ("_owner_device_endpoint", "owner-device-endpoint"),
                             ("_teleport_target", "teleport-target")):
            endpoint = getattr(self, field, None)
            if endpoint is not None:
                setattr(self, field, None)
                attempt(endpoint.close, label)
        def close_autoupdate() -> None:
            if not self._autoupdate.stop(
                timeout=dict(_CLOSE_STEP_BUDGETS)["autoupdate"]
            ):
                stage = getattr(self._autoupdate, "stop_incomplete_stage", None)
                raise RuntimeError(
                    f"auto-update authority did not drain: {stage or 'unknown'}"
                )

        attempt(close_autoupdate, "autoupdate")
        # Before any collaborator the restore thread might be inside is torn
        # down.  Bounded on purpose -- see the join method's docstring.
        attempt(self._join_restore_thread, "restore-thread")

        # A new epoch may acquire home immediately after lock release. Drain
        # this epoch's metadata writer before any domain or ownership teardown.
        if self._database_health is not None:
            close_result(
                close_steps, lambda: self._database_health.close(timeout=5.0),
                "database-health", "database health watchdog still owns metadata writer",
                preserve_dependencies=True,
            )

        if self._server is not None:
            server = self._server
            self._server = None
            attempt(server.close, "ipc-server")
        mobile_admission = getattr(self, "_mobile_admission_server", None)
        if mobile_admission is not None:
            self._mobile_admission_server = None
            attempt(mobile_admission.close, "mobile-admission")
        if self._accept_reserve_fd is not None:
            reserve_fd = self._accept_reserve_fd
            self._accept_reserve_fd = None
            attempt(lambda: os.close(reserve_fd), "reserve-fd")
        onboarding_port = getattr(self, "_onboarding_port", None)
        if onboarding_port is not None:
            close_onboarding = getattr(onboarding_port, "close", None)
            if callable(close_onboarding):
                attempt(close_onboarding, "onboarding-port")
        # A socket close cannot interrupt a handler already inside a domain
        # wait. If any worker remains, keep every domain it may still touch
        # alive and let a later close retry after the worker settles.
        attempt(self._close_ipc_clients, "ipc-clients", preserve_dependencies=True)
        if self._ipc_request_owner is not None:
            request_owner = self._ipc_request_owner
            if close_result(
                close_steps, lambda: request_owner.close(5.0), "ipc-request-owner",
                "IPC requests did not settle before domain teardown",
                preserve_dependencies=True,
            ):
                self._ipc_request_owner = None
        attempt(self._stop_grant_recheck, "grant-recheck", preserve_dependencies=True)
        if self._service_manager is not None:
            service_timeout = dict(_CLOSE_STEP_BUDGETS)["service-connect"]
            close_result(
                close_steps, lambda: self._close_service_connect(service_timeout),
                "service-connect", "service-connect authority did not drain before shared dependencies",
                preserve_dependencies=True,
            )
        # GC may be inside route/routine/Agent destruction. Drain it before
        # any of those dependencies, including a collector retained by startup
        # degradation. Other degraded component close semantics are unchanged.
        if self._pac_gc is not None:
            pac_gc = self._pac_gc
            if close_result(
                close_steps, lambda: pac_gc.close(5.0), "pac-gc",
                "PAC GC service did not stop before deadline",
                preserve_dependencies=True,
            ):
                self._pac_gc = None
        from mobe.core.domain.pac.actors.gc  import PacGc
        for collector in tuple(self._degraded_workflow_handles):
            if isinstance(collector, PacGc):
                if close_result(
                    close_steps, lambda: collector.close(5.0), "degraded-pac-gc",
                    "degraded PAC GC service did not stop before deadline",
                    preserve_dependencies=True,
                    completion_key=("degraded-pac-gc", id(collector)),
                ):
                    self._degraded_workflow_handles.remove(collector)
        if self._dispatch_diagnostics is not None:
            diagnostics = self._dispatch_diagnostics
            if close_result(
                close_steps, lambda: diagnostics.close(5.0), "dispatch-diagnostics",
                "dispatch diagnostics did not drain",
                preserve_dependencies=True,
            ):
                self._dispatch_diagnostics = None
        attempt(lambda: self.socket_path.unlink(missing_ok=True), "socket-file")
        attempt(lambda: (self.state_dir / "daemon.json").unlink(missing_ok=True), "daemon-json")
        self._maintenance_generation += 1
        mailbox_timeout = dict(_CLOSE_STEP_BUDGETS)["org-request-mailbox-worker"]
        attempt(lambda: stop_mailbox_worker(self, mailbox_timeout), "org-request-mailbox-worker")
        if final:
            attempt(lambda: finish_login_refresh(self, mailbox_timeout), "login-refresh-answer")
        close_result(
            close_steps, lambda: self._maintenance_scheduler.shutdown(5.0),
            "maintenance-scheduler",
            "maintenance callback did not stop; refusing unsafe domain teardown",
            preserve_dependencies=True,
        )
        if getattr(self, "_stop_recipient_wake_observer", None) is not None:
            stop_recipient_wake_observer = self._stop_recipient_wake_observer
            self._stop_recipient_wake_observer = None
            attempt(stop_recipient_wake_observer, "recipient-wake-observer")
        if self._member_turn_cadence is not None:
            member_turn_cadence = self._member_turn_cadence
            if close_result(
                close_steps, lambda: member_turn_cadence.close(5.0),
                "member-turn-cadence",
                "member turn recovery did not drain before inbox teardown",
                preserve_dependencies=True,
            ):
                self._member_turn_cadence = None
        attempt(lambda: close_agent_directory(self, timeout=dict(_CLOSE_STEP_BUDGETS)["agent-directory-revision"]), "agent-directory-revision")
        if self._dispatch_cadence is not None:
            cadence = self._dispatch_cadence
            if close_result(
                close_steps, lambda: cadence.close(5.0), "dispatch-cadence",
                "dispatch runtime did not drain; refusing unsafe domain teardown",
                preserve_dependencies=True,
            ):
                self._dispatch_cadence = None
        org_maintenance = getattr(self, "_org_maintenance_cadence", None)
        if org_maintenance is not None:
            if close_result(
                close_steps, lambda: org_maintenance.close(5.0),
                "org-maintenance-cadence",
                "org maintenance did not drain; refusing unsafe sidecar teardown",
                preserve_dependencies=True,
            ):
                self._org_maintenance_cadence = None
        if self._forwarding_cadence is not None:
            if close_result(
                close_steps, lambda: self._forwarding_cadence.close(5.0),
                "forwarding-cadence",
                "forwarding effects did not drain; refusing unsafe sidecar teardown",
                preserve_dependencies=True,
            ):
                self._forwarding_cadence = None
        admission_cadence = getattr(self, "_service_admission_cadence", None)
        if admission_cadence is not None:
            if close_result(
                close_steps, lambda: admission_cadence.close(5.0),
                "service-admission-cadence",
                "admission effects did not drain; refusing unsafe sidecar teardown",
                preserve_dependencies=True,
            ):
                self._service_admission_cadence = None
        self._service_admission_enforcer = None
        if self._restore_wake_cadence is not None:
            cadence = self._restore_wake_cadence
            if close_result(
                close_steps, lambda: cadence.close(5.0), "restore-wake-cadence",
                "restore wake effects did not drain",
                preserve_dependencies=True,
            ):
                self._restore_wake_cadence = None
        if self._session_route_coordinator is not None:
            coordinator = self._session_route_coordinator
            if close_result(
                close_steps, lambda: coordinator.close(5.0),
                "session-route-coordinator",
                "session route effects did not drain; refusing unsafe route teardown",
                preserve_dependencies=True,
            ):
                self._session_route_coordinator = None
        if self._runtime is not None:
            runtime = self._runtime
            if close_result(
                close_steps, lambda: runtime.stop() is not False,
                "dispatch-runtime",
                "dispatch runtime did not drain; refusing unsafe domain teardown",
                preserve_dependencies=True,
            ):
                self._runtime = None
        for attribute in ("_quota_watchdog", "_inbox_watchdog"):
            watchdog = getattr(self, attribute)
            if watchdog is not None:
                if close_result(
                    close_steps, lambda: watchdog.close(5.0), attribute[1:],
                    f"{attribute[1:]} did not drain before delivery teardown",
                    preserve_dependencies=True,
                ):
                    setattr(self, attribute, None)
        if self._operator_alarm_delivery is not None:
            operator_alarms = self._operator_alarm_delivery
            self._operator_alarm_delivery = None

            def close_operator_alarms() -> None:
                if not operator_alarms.close(
                    dict(_CLOSE_STEP_BUDGETS)["operator-alarms"]
                ):
                    raise RuntimeError("operator alarm delivery did not drain")

            attempt(close_operator_alarms, "operator-alarms")
        attempt(self._flush_agent_activity, "agent-activity")
        if self._routine_service is not None:
            if self._routine_coordinator is not None:
                coordinator = self._routine_coordinator
                if close_result(
                    close_steps, lambda: coordinator.close(5.0),
                    "routine-coordinator", "routine coordinator did not drain",
                    preserve_dependencies=True,
                ):
                    self._routine_coordinator = None
            routine_service = self._routine_service
            self._routine_service = None
            attempt(routine_service.close, "routine-service")
        if self._remote_workflow is not None:
            remote_workflow = self._remote_workflow
            attempt(
                remote_workflow.close_registrations,
                "remote-workflow-registrations",
                preserve_dependencies=True,
            )
            if close_result(
                close_steps, lambda: remote_workflow.shutdown(5.0),
                "remote-workflow-registrations",
                "remote workflow handlers did not drain before deadline",
                preserve_dependencies=True,
                completion_key="remote-workflow-drain",
            ):
                self._remote_workflow = None
        if self._held_reminder is not None:
            held_reminder = self._held_reminder
            self._held_reminder = None
            attempt(held_reminder.close, "pac-held-reminder")
        if self._workflow_service is not None:
            workflow_service = self._workflow_service
            if attempt(
                workflow_service.close,
                "workflow-service",
                preserve_dependencies=True,
            ):
                self._workflow_service = None
        for handle in self._degraded_workflow_handles:
            close_steps.run(
                handle.close, "degraded-workflow-component",
                completion_key=("degraded-workflow-component", id(handle)),
            )
        self._degraded_workflow_handles.clear()
        if self._pac_actor_service is not None:
            pac_actor_service = self._pac_actor_service
            if close_result(
                close_steps, lambda: pac_actor_service.close(5.0),
                "pac-actor-service", "PAC actor service did not drain before deadline",
                preserve_dependencies=True,
            ):
                self._pac_actor_service = None
        if self._pac_graph_authority is not None:
            graph_authority = self._pac_graph_authority
            if close_result(
                close_steps, lambda: graph_authority.close(5.0),
                "pac-graph-authority",
                "PAC graph authority did not drain before sender teardown",
                preserve_dependencies=True,
            ):
                self._pac_graph_authority = None
        from mobe.core.app.composition.conversations import close_conversation_recorder
        attempt(lambda: close_conversation_recorder(self), "conversation-recorder")
        from mobe.core.app.composition.cells import close_cell_runtime
        attempt(lambda: close_cell_runtime(self), "cell-runtime")
        if self._lifecycle_manager is not None:
            lifecycle_manager = self._lifecycle_manager
            if close_result(
                close_steps, lambda: lifecycle_manager.drain(5.0),
                "lifecycle-manager", "lifecycle manager did not drain before deadline",
                preserve_dependencies=True,
            ):
                self._lifecycle_manager = None
        for lifecycle_port in self._lifecycle_domain_ports:
            close_result(
                close_steps, lambda: lifecycle_port.drain(5.0),
                f"lifecycle-port:{lifecycle_port.domain}",
                f"{lifecycle_port.domain} lifecycle port did not drain",
                completion_key=("lifecycle-port", id(lifecycle_port)),
            )
        self._lifecycle_domain_ports = ()
        if self._route_registration is not None:
            route_registration = self._route_registration
            attempt(
                route_registration.close_registrations,
                "route-registration-registrations",
                preserve_dependencies=True,
            )
            if close_result(
                close_steps, lambda: route_registration.drain(5.0),
                "route-registration", "route registration did not drain before deadline",
                preserve_dependencies=True,
            ):
                self._route_registration = None
                self._routes = None
        if self._lifecycle_router is not None:
            lifecycle_router = self._lifecycle_router
            if attempt(
                lifecycle_router.close,
                "lifecycle-router",
                preserve_dependencies=True,
            ):
                self._lifecycle_router = None
        if close_result(
            close_steps, lambda: self._restore_policy.close(5.0),
            "restore-policy", "restore policy authority did not drain",
            preserve_dependencies=True,
        ):
            self._restore_policy_finalizer.detach()
        if close_result(
            close_steps, lambda: self._blocking_failures.close(5.0),
            "blocking-failures", "blocking failure authority did not drain",
            preserve_dependencies=True,
        ):
            self._blocking_failures_finalizer.detach()
        self._close_harnesses_before_agent_domains(final=final, close_steps=close_steps)
        with self._registry_management_lock:
            management = self._registry_management
            self._registry_management = None
        if management is not None:
            close_result(
                close_steps, lambda: management.close(5.0),
                "registry-management", "management authority did not drain",
                preserve_dependencies=True,
            )
        if self._delivery_hooks is not None:
            delivery_hooks = self._delivery_hooks
            self._delivery_hooks = None

            def close_delivery_hooks() -> None:
                if not delivery_hooks.close(_TURN_HOOK_CLOSE_TIMEOUT):
                    raise RuntimeError("delivery intercept port did not drain")

            attempt(close_delivery_hooks, "delivery-hooks")
        if self._hook_bus is not None:
            hook_bus, self._hook_bus, self._daemon_hooks = self._hook_bus, None, None

            def close_hook_bus() -> None:
                if not hook_bus.close(dict(_CLOSE_STEP_BUDGETS)["hook-bus"]):
                    raise RuntimeError("hook bus did not drain")

            attempt(close_hook_bus, "hook-bus")
        session_host = self._session_plugins
        if self._hook_consumers is not None or session_host is not None:
            hook_consumers = self._hook_consumers or {}
            self._hook_consumers = None
            self._session_plugins = None

            def close_hook_consumers() -> None:
                from mobe.core.app.session_plugins import close_app_session_plugins

                try:
                    if session_host is not None:
                        close_app_session_plugins(session_host, timeout=_TURN_HOOK_CLOSE_TIMEOUT)
                finally:
                    for name in sorted(hook_consumers):
                        close = getattr(hook_consumers[name], "close", None)
                        if callable(close) and not close(_TURN_HOOK_CLOSE_TIMEOUT):
                            raise RuntimeError(f"hook consumer {name!r} did not drain")

            attempt(close_hook_consumers, "hooks-consumers")
        attempt(self._close_adapter_operations, "adapter-operations")
        if self._adapters is not None:
            adapters = self._adapters
            self._adapters = None
            attempt(adapters.stop, "adapters")
        self._lark_client = None
        if self._lark_events is not None:
            lark_events = self._lark_events
            if attempt(
                lark_events.close,
                "lark-events",
                preserve_dependencies=True,
            ):
                self._lark_events = None
        if getattr(self, "_recipient_wakes", None) is not None:
            recipient_wakes = self._recipient_wakes
            if close_result(
                close_steps, lambda: recipient_wakes.close(5.0),
                "recipient-wakes", "recipient wakes did not settle before inbox teardown",
                preserve_dependencies=True,
            ):
                self._recipient_wakes = None
        if self._inbox is not None:
            inbox = self._inbox
            self._inbox = None
            shutdown_inbox = getattr(inbox, "shutdown", None)
            if callable(shutdown_inbox):
                attempt(shutdown_inbox, "inbox")
            else:
                # Isolated legacy test fixtures can still inject the old
                # state engine directly. Production composition never does.
                inbox_type = type(inbox)
                if (
                    inbox_type.__module__ == "mobe.core.domain.messaging.inbox.service"
                    and inbox_type.__name__ == "InboxService"
                ):
                    attempt(lambda: inbox_type.close(inbox), "inbox-store")
        self._inbox_coordinator = None
        if self._usage_cache is not None:
            usage_cache = self._usage_cache
            if close_result(
                close_steps, lambda: usage_cache.stop(timeout=2.0),
                "usage-cache", "usage authority did not drain",
            ):
                self._usage_cache = None
        if self._orgfs_runtime is not None:
            orgfs_runtime = self._orgfs_runtime
            self._orgfs_runtime = None
            self._org_context_bridge = None
            attempt(orgfs_runtime.close, "orgfs-runtime")
        for resource_name in (
            "_actor_token",
            "_duplicate_watch",
            "_org_endpoint",
            "_user_endpoint",
            "_status_endpoint",
            "_endpoint",
            "_directory",
        ):
            resource = getattr(self, resource_name)
            if resource is not None:
                if attempt(
                    resource.close,
                    resource_name[1:],
                    preserve_dependencies=resource_name != "_directory",
                ):
                    setattr(self, resource_name, None)
        close_result(
            close_steps, lambda: self._route_gateway_cache.close(5.0),
            "route-gateway-cache", "outbound route gateways did not drain",
            preserve_dependencies=True,
        )
        for gateway_owner in tuple(self._outbound_gateway_owners):
            close_result(
                close_steps, lambda: gateway_owner.close(5.0),
                "outbound-gateway", "outbound Lark gateway did not drain",
                preserve_dependencies=True,
                completion_key=("outbound-gateway", id(gateway_owner)),
            )
        self._outbound_gateway_owners.clear()
        status_refresh = getattr(self, "_status_refresh", None)
        if status_refresh is not None:
            attempt(lambda: status_refresh.close(timeout=1.0), "status-refresh")
        self._presence = None
        self._user_delivery = None
        close_shutdown_tail(
            self,
            close_steps,
            logout_reason=STOP_LOGOUT,
            logout_timeout=_LOGOUT_TRANSPORT_TIMEOUT,
        )
        if not final and len(close_steps.errors) == 1:
            raise close_steps.errors[0]
        if not final and close_steps.errors:
            raise BaseExceptionGroup("daemon shutdown failed", close_steps.errors)
        return tuple(close_steps.errors)

    def _close_harnesses_before_agent_domains(
        self,
        *,
        final: bool = False,
        close_steps: ShutdownCloseSteps | None = None,
    ) -> None:
        close_harnesses_before_agent_domains(
            self,
            final=final,
            close_steps=close_steps,
        )

    def _trace_presence_announcement(self) -> None:
        if not getattr(self, "_trace_presence_enabled", False):
            return
        try:
            self._log(
                "info", "zenoh", "zenoh.presence.announced", nodeId=self.node_id,
                key=KeySpace().actor_liveliness(self.node_id),
            )
        except Exception:
            pass

    def _trace_presence_observation(self, event: Any) -> None:
        if (
            event.kind == "actor"
            and event.admission == "accepted"
            and classify_target_identity(event.identity) == TARGET_KIND_HOST
        ):
            self._status_refresh.record_observation(
                f"host-presence:{event.identity}",
                "unknown" if event.change == "delete" else "online",
                observed_at_ms=event.observed_at_ms,
            )
        if not getattr(self, "_trace_presence_enabled", False):
            return
        # The existing logger admits bytes without waiting for file I/O.
        self._log(
            "info", "zenoh", "zenoh.presence.observed",
            nodeId=self.node_id, key=event.key, kind=event.kind,
            change=event.change, observedAtMs=event.observed_at_ms,
            sampleGeneration=event.sample_generation,
            presenceGeneration=event.presence_generation,
            transportGeneration=event.transport_generation,
            callbackHistoryComplete=event.history_complete,
            admission=event.admission,
        )

    def _trace_presence_snapshot(self, hosts: list[str] | None) -> None:
        if not getattr(self, "_trace_presence_enabled", False):
            return
        try:
            transport = self._transport.projection()
            presence = self._presence.inner.presence_projection()
            presence_hosts = sorted(
                actor for actor in presence.actors
                if classify_target_identity(actor) == TARGET_KIND_HOST
            )
            self._log(
                "info", "zenoh", "zenoh.presence.snapshot", nodeId=self.node_id,
                hosts=[host[:512] for host in hosts[:32]] if hosts is not None else None,
                hostsTruncated=len(hosts) > 32 if hosts is not None else False,
                transportGeneration=transport.generation,
                callbackHistoryComplete=transport.callbacks_complete,
                pending=transport.pending, registrations=transport.registrations,
                rejected=transport.rejected, staleCallbacks=transport.stale_callbacks,
                presenceGeneration=presence.generation,
                presenceComplete=presence.complete,
                presenceRejected=presence.rejected,
                presenceActors=[actor[:512] for actor in sorted(presence.actors)[:32]],
                presenceActorsTruncated=len(presence.actors) > 32,
                presenceHosts=[host[:512] for host in presence_hosts[:32]],
                presenceHostsTruncated=len(presence_hosts) > 32,
            )
        except Exception:
            # Diagnostics are best effort; they must not change hosts output.
            pass

    def _request_stop(self, source: str, signal_number: int | None = None) -> None:
        self.stop_policy.note(source)
        trace = getattr(self, "_stop_request_trace", None)
        if trace is None:
            self.stop_event.set()
        else:
            trace.request(self.stop_event, source, signal_number)

    def _install_signal_handlers(self) -> dict[int, Any]:
        previous: dict[int, Any] = {}

        def stop(_signum: int, _frame: FrameType | None) -> None:
            self._request_stop("signal", _signum)

        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGINT, signal.SIGTERM):
                previous[signum] = signal.getsignal(signum)
                signal.signal(signum, stop)
        return previous

    @staticmethod
    def _restore_signal_handlers(previous: dict[int, Any]) -> None:
        for signum, handler in previous.items():
            signal.signal(signum, handler)

    def _agent_blocked_notifier(self, text: str, *, idempotency_key: str) -> Any:
        self._log("warn", "daemon", "agent.blocked.notice", idempotencyKey=idempotency_key, text=text)
        return SimpleNamespace(delivered=True)

    def _provider_auth_notifier(self, text: str, *, idempotency_key: str) -> Any:
        self._log("warn", "daemon", "provider_auth.notice", idempotencyKey=idempotency_key, text=text)
        return SimpleNamespace(delivered=True)

    def _report_legacy_agent_home(self, actor: str, reason: str) -> None:
        """Emit the legacy fallback once for each actor in this daemon epoch."""

        with self._legacy_agent_home_log_lock:
            if actor in self._legacy_agent_home_logged:
                return
            self._legacy_agent_home_logged.add(actor)
        self._log(
            "warn",
            "daemon",
            "agent.home.legacy_path",
            actor=actor,
            reason=reason,
        )

    def _report_agent_runtime_notices(self, context: Any) -> None:
        """Emit each P2 runtime-context notice once per actor/code/path.

        Headless launch, transfer, and admin-create paths otherwise surface
        runtime notices only through the returned context JSON; the daemon
        log line is the durable operator surface (agent-git-identity review,
        2026-11-03).  The migration notice itself is one-shot by
        construction (the legacy directory is renamed aside), so the dedup
        key only guards repeated logging of the same context object.
        """

        for notice in tuple(getattr(context, "notices", ()) or ()):
            key = (notice.actor, notice.code, notice.path)
            lock, logged = self._agent_runtime_notice_log
            with lock:
                if key in logged:
                    continue
                logged.add(key)
            self._log(
                "warn",
                "daemon",
                notice.code,
                actor=notice.actor,
                path=notice.path,
                message=notice.message,
            )
