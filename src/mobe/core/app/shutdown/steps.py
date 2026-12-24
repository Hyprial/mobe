"""Shared failure handling for the daemon's ordered shutdown steps.

The embedded close path raises at dependency boundaries so a caller can retry
without dismantling resources that a still-running worker may need. The process
exit path uses final mode, which records the same failure and lets independent
later steps run before the process leaves.

A stop that ends the process must not lose the answer to a login refresh that
was already sent (#2557).  It refuses new refreshes at its beginning and waits
for the running one inside the budget of the mailbox worker step.  The wait has
no budget of its own because the longest possible stop already uses all the
time that the service manager allows.  It is a step of its own because a
logout that turns into a final stop does not repeat the worker step; the time
the worker used is kept, so both together never exceed the one budget.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import suppress
from typing import Any

from mobe.kernel import DAEMON_CLOSE_STEP_BUDGETS, Logger


def shutdown_tail_trace(application: Any) -> Callable[..., None]:
    """Write final diagnostics to the daemon log after its async writer closes."""
    logger = getattr(application, "_logger", None)
    if not isinstance(logger, Logger):
        return application._log_trace
    tail_logger = Logger.daemon(logger.state_dir, name=logger.name, rotation_hook=logger.rotation_hook)

    def trace(level: str, event: str, **fields: Any) -> None:
        with suppress(OSError):
            tail_logger.log(level, event, **fields)

    return trace


class ShutdownCloseSteps:
    """Run close operations while preserving retry or final-exit semantics."""

    def __init__(
        self,
        log_trace: Callable[..., Any],
        *,
        final: bool,
        completed: set[str | tuple[str, int]] | None = None,
    ) -> None:
        self.log_trace = log_trace
        self._final = final
        self._completed = completed
        self.errors: list[BaseException] = []
        self.dependency_failed = False

    def run(
        self,
        operation: Callable[[], Any],
        resource: str,
        *,
        preserve_dependencies: bool = False,
        completion_key: str | tuple[str, int] | None = None,
        repeat: bool = False,
    ) -> bool:
        completed = None if repeat else self._completed
        key = resource if completion_key is None else completion_key
        if completed is not None and key in completed:
            return True
        self.log_trace("info", "daemon.close.begin", resource=resource)
        started = time.monotonic()
        try:
            operation()
        except BaseException as error:
            self.errors.append(error)
            if preserve_dependencies:
                self.dependency_failed = True
            fields: dict[str, object] = {
                "resource": resource,
                "errorType": type(error).__name__,
                "error": str(error)[:500],
                "elapsedMs": int((time.monotonic() - started) * 1000),
            }
            original = error.__cause__
            if original is not None:
                fields.update(
                    originalErrorType=type(original).__name__,
                    originalError=str(original)[:500],
                )
            self.log_trace("warn", "daemon.close.failed", **fields)
            if preserve_dependencies and not self._final:
                raise
            return False
        self.log_trace(
            "info",
            "daemon.close.end",
            resource=resource,
            elapsedMs=int((time.monotonic() - started) * 1000),
        )
        if completed is not None:
            completed.add(key)
        return True

    def retained(self, resource: str, message: str) -> None:
        self.log_trace(
            "warn",
            "daemon.close.retained",
            resource=resource,
            detail=message,
        )


def require_complete(complete: bool, message: str) -> None:
    """Turn a false close result into the failure handled by a close runner."""

    if not complete:
        raise RuntimeError(message)


def settle_login_refresh(application: Any, timeout: float) -> None:
    """Refuse new login refreshes and wait at most ``timeout`` seconds for the running one."""

    from mobe.identity import IdentityCredentialService

    if (home := getattr(application, "mobe_home", None)) is not None:
        IdentityCredentialService.settle_login_refresh(home, timeout)


def stop_mailbox_worker(application: Any, timeout: float) -> None:
    """Stop the mailbox worker and note how much of the step's time it used."""

    from mobe.core.domain.cells.kinds.org.interface import stop_org_request_mailbox_worker_for_app

    began = time.monotonic()
    try:
        stop_org_request_mailbox_worker_for_app(application, timeout=timeout)
    finally:
        application._mailbox_worker_stop_seconds = time.monotonic() - began


def finish_login_refresh(application: Any, timeout: float) -> None:
    """Wait for a running login refresh with the part of ``timeout`` that the mailbox worker left."""

    used = getattr(application, "_mailbox_worker_stop_seconds", 0.0)
    settle_login_refresh(application, max(0.0, timeout - used))


def close_result(
    steps: ShutdownCloseSteps,
    operation: Callable[[], bool],
    resource: str,
    message: str,
    *,
    preserve_dependencies: bool = False,
    completion_key: str | tuple[str, int] | None = None,
) -> bool:
    """Run a boolean close operation through the shared failure policy."""

    def checked_operation() -> None:
        try:
            require_complete(operation(), message)
        except BaseException as error:
            if str(error) == message:
                raise
            raise RuntimeError(message) from error

    return steps.run(
        checked_operation,
        resource,
        preserve_dependencies=preserve_dependencies,
        completion_key=completion_key,
    )


def halt_harness_starts(application: Any) -> None:
    """Begin the stop by starting no Agent process any more (#2580).

    The harness domain itself closes much later, after steps that each wait
    seconds.  Until then its retries and restarts would go on launching.
    """

    halt = getattr(getattr(application, "_harnesses", None), "halt_starts", None)
    if callable(halt):
        require_complete(
            halt() is not False, "starts are refused, but unfinished ones were not told to end"
        )


def close_harnesses_before_agent_domains(
    application: Any,
    *,
    final: bool,
    close_steps: ShutdownCloseSteps | None,
) -> None:
    """Retire launch users, with diagnostics supplied by the enclosing close.

    Harness stop may report no drain status. Only an explicit False signals
    an incomplete drain, as on the embedded close path before these steps.
    """

    local_steps = close_steps is None
    steps = close_steps or ShutdownCloseSteps(lambda *_args, **_fields: None, final=final)

    def attempt(
        operation: Callable[[], Any], resource: str, *, preserve_dependencies: bool = False
    ) -> bool:
        return steps.run(
            operation,
            resource,
            preserve_dependencies=preserve_dependencies,
        )

    harnesses = application._harnesses
    if harnesses is not None:
        stop_harnesses = getattr(harnesses, "stop", None)
        stop_succeeded = (
            steps.run(stop_harnesses, "harnesses", preserve_dependencies=True, repeat=True)
            if callable(stop_harnesses)
            else True
        )
        drain_complete = False
        if stop_succeeded:
            drain_complete = close_result(
                steps,
                lambda: getattr(harnesses, "drain_complete", None) is not False,
                "harnesses",
                "harness domain did not drain before deadline",
                preserve_dependencies=True,
            )
            if drain_complete:
                application._harnesses = None
        if final and not drain_complete:
            cleanup = getattr(harnesses, "cleanup_member_processes", None)
            if callable(cleanup):
                close_result(
                    steps,
                    lambda: cleanup(dict(DAEMON_CLOSE_STEP_BUDGETS)["harness-member-process-cleanup"]),
                    "harness-member-process-cleanup",
                    "daemon-owned member processes did not stop before deadline",
                    preserve_dependencies=True,
                )
    supervisor = getattr(application, "_member_terminal_supervisor", None)
    if supervisor is not None:
        attempt(
            supervisor.close_for_daemon_shutdown,
            "member-terminal-supervisor",
            preserve_dependencies=True,
        )
    connector = getattr(application, "_member_terminal_connector", None)
    if connector is not None and attempt(
        connector.close,
        "member-terminal-connector",
        preserve_dependencies=True,
    ):
        application._member_terminal_connector = None
    provider_auth = getattr(application, "_provider_auth", None)
    if provider_auth is not None and close_result(
        steps,
        lambda: provider_auth.close(5.0),
        "provider-auth",
        "provider auth authority did not drain",
        preserve_dependencies=True,
    ):
        application._provider_auth = None
    domains = application._agent_session_domains
    if domains is not None and close_result(
        steps,
        lambda: domains.close(shutdown_hosts=False),
        "agent-session-domains",
        "session/agent domains did not drain before deadline",
        preserve_dependencies=True,
    ):
        application._agent_domains_finalizer.detach()
    if local_steps and steps.errors:
        if len(steps.errors) == 1:
            raise steps.errors[0]
        raise BaseExceptionGroup("daemon shutdown failed", steps.errors)


def close_shutdown_tail(
    application: Any,
    steps: ShutdownCloseSteps,
    *,
    logout_reason: str,
    logout_timeout: float,
) -> None:
    """Close transport, ownership and actor-host resources at the end.

    The lease releases while its actor host is still alive. Releasing it later,
    during the final exit steps, would find the host already stopped and leave
    the ownership marker behind. The final step remains an idempotent
    confirmation.

    Actor hosts are the last shared resource. Every consumer that borrows one,
    including usage, hooks, log writers and later owners, has closed by now, so
    stopping the hosts here cannot pull a lane out from under a close that still
    needs it. A partial or synthetic application without a registry owns no
    hosts, so there is nothing to stop.
    """

    publisher = getattr(application, "_fetch_receipt_publisher", None)
    if publisher is not None and close_result(
        steps,
        lambda: publisher.close(5.0),
        "fetch-receipt-publisher",
        "fetch receipt hints did not drain before transport teardown",
        preserve_dependencies=True,
    ):
        application._fetch_receipt_publisher = None
    transport = getattr(application, "_transport", None)
    if transport is not None:
        def close_transport() -> Any:
            if getattr(application, "stop_reason", None) == logout_reason:
                return transport.close(timeout=logout_timeout)
            return transport.close()

        if steps.run(close_transport, "zenoh-transport", preserve_dependencies=True):
            application._transport = None
    supervisor = getattr(application, "_forwarding_supervisor", None)
    if supervisor is not None and steps.run(
        supervisor.close,
        "forwarding-supervisor",
        preserve_dependencies=True,
    ):
        application._forwarding_supervisor = None
    discovery = getattr(application, "_forwarding_discovery", None)
    if discovery is not None and steps.run(discovery.close, "forwarding-sidecar"):
        application._forwarding_discovery = None
    lock_stream = getattr(application, "_lock_stream", None)
    if lock_stream is not None:
        if steps.dependency_failed:
            steps.retained(
                "home-lock",
                "home lock retained while a shutdown dependency is incomplete",
            )
        elif steps.run(lock_stream.close, "home-lock"):
            application._lock_stream = None
    close_result(
        steps,
        lambda: application._state_persistence.close(5.0),
        "state-persistence",
        "state persistence authority did not drain",
    )
    close_result(
        steps,
        lambda: application._maintenance_watchdog.close(timeout=5.0),
        "maintenance-watchdog",
        "maintenance watchdog still owns reporting work",
        preserve_dependencies=True,
    )
    close_result(
        steps,
        lambda: application._gateway_logger.close(timeout=5.0),
        "gateway-logger",
        "gateway log writer did not drain",
    )
    steps.log_trace = shutdown_tail_trace(application)
    close_result(
        steps,
        lambda: application._logger.close(timeout=5.0),
        "logger",
        "daemon log writer did not drain",
    )
    home_guard = getattr(application, "_home_guard", None)
    if home_guard is not None:
        if steps.dependency_failed:
            steps.retained(
                "home-lease",
                "home lease retained while a shutdown dependency is incomplete",
            )
        else:
            steps.run(application._close_home_lease, "home-lease")
    actor_hosts = getattr(application, "_actor_hosts", None)
    if actor_hosts is not None:
        close_result(
            steps,
            lambda: actor_hosts.shutdown(5.0),
            "actor-hosts",
            "actor hosts did not shut down",
        )
