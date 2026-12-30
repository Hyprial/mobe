"""Daemon-compatible harness launcher composition."""

from __future__ import annotations

import shutil
from collections.abc import Callable, Mapping
from dataclasses import replace
from functools import partial

from mobe.error import codes
from mobe.kernel import ManagedHarnessProcess
from mobe.kernel import WORKER_HARNESS, HarnessLaunchSpec

from mobe.core.runtime.harness.protocol.common  import HarnessStartError
from mobe.core.runtime.ports.interface import DeliveryEnqueueGate
from mobe.core.edge.adapters.harness.python_worker  import (
    PYTHON_WORKER_STARTUP_TIMEOUT_SECONDS_DEFAULT,
    PythonHarnessProcess,
)
from mobe.core.runtime.harness.streaming.protocol  import TurnCompletedObserver
from mobe.identity import ChildEnvironmentLaunch
from .interactive_env import (
    STORED_MODEL_KEY_REFUSED,
    agent_git_environment,
    no_proxy_warnings,
    project_interactive_environment,
)
from mobe.core.runtime.harness.worker_channel  import WorkerChannel

WorkerChannelFactory = Callable[[HarnessLaunchSpec], WorkerChannel | None]

#: P1b B1: (spec, worker channel) → the complete child environment launch.
#: Returning ``None`` keeps the carrier's legacy env handling; raising fails
#: the worker start loudly (no ambient fallback exists by construction).
ChildEnvironmentFactory = Callable[
    [HarnessLaunchSpec, WorkerChannel], "ChildEnvironmentLaunch | None"
]
InteractiveConnector = Callable[
    [HarnessLaunchSpec, WorkerChannel | None, ChildEnvironmentLaunch | None, Mapping[str, str]],
    ManagedHarnessProcess,
]

_CREDENTIAL_SUFFIXES = ("API_KEY", "APIKEY", "_TOKEN", "SECRET_KEY", "_PASSWORD")


class InteractiveHarnessStartError(HarnessStartError):
    """An interactive launch refusal carrying a stable wire code."""

    def __init__(self, code: str, spec: HarnessLaunchSpec, reason: str) -> None:
        super().__init__(spec.harness, (), reason)
        self.code = code


def _has_interactive_credentials(environment: Mapping[str, str]) -> bool:
    return any(
        value and name.upper().endswith(_CREDENTIAL_SUFFIXES)
        for name, value in environment.items()
    )


def _interactive_key_refusal(spec: HarnessLaunchSpec) -> InteractiveHarnessStartError:
    return InteractiveHarnessStartError(
        codes.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED,
        spec,
        STORED_MODEL_KEY_REFUSED,
    )


def is_streaming_spec(spec: HarnessLaunchSpec) -> bool:
    """True when messages go straight to a worker process inside the daemon."""

    return spec.harness == WORKER_HARNESS


class HarnessLauncher:
    """Starts Jev as a worker inside the daemon and every other harness in a terminal.

    A connector receives the spec, its worker channel, a projected launch,
    and a gateway-only environment when there is no resolved launch.
    """

    def __init__(
        self,
        *,
        env: Mapping[str, str] | None = None,
        python_worker_factory: Callable[[HarnessLaunchSpec], ManagedHarnessProcess]
        | None = None,
        worker_channel_factory: WorkerChannelFactory | None = None,
        child_environment_factory: "ChildEnvironmentFactory | None" = None,
        turn_completed_observer: TurnCompletedObserver | None = None,
        interactive_connectors: Mapping[str, InteractiveConnector] | None = None,
        python_delivery_gate: DeliveryEnqueueGate,
    ) -> None:
        self._python_delivery_gate = python_delivery_gate
        # Absent a factory the worker channel is None, so the managed worker
        # keeps its pre-fix ambient configuration; only a daemon that wires the
        # factory gives each worker its own canonical Harness identity.
        self._worker_channel_factory = worker_channel_factory
        # P1b B1: per-worker complete child environment (resolver →
        # LaunchSpec private values → build_complete_child_environment).
        self._child_environment_factory = child_environment_factory
        self._legacy_env = env
        self._turn_completed_observer = turn_completed_observer
        self._python_worker_uses_observer = python_worker_factory is None
        self._python_worker_factory = python_worker_factory or self._make_python_process
        self._connectors = dict(interactive_connectors or {})

    def _worker_channel_for(self, spec: HarnessLaunchSpec) -> WorkerChannel | None:
        if self._worker_channel_factory is None:
            return None
        return self._worker_channel_factory(spec)

    def _complete_launch_for(
        self, spec: HarnessLaunchSpec, channel: WorkerChannel | None
    ) -> "ChildEnvironmentLaunch | None":
        """The per-worker complete environment, or None to keep legacy env.

        A factory returning a launch makes the carrier spawn under complete
        replacement; a factory refusing (raising) fails the start loudly —
        there is no ambient fallback path by construction.
        """

        launch = (None if self._child_environment_factory is None or channel is None
                  else self._child_environment_factory(spec, channel))
        if spec.model_binding is not None and not (
            isinstance(launch, ChildEnvironmentLaunch) and launch.model_execution is not None
            and launch.model_execution.model_id == spec.model and spec.model_provider is None
        ):
            from mobe.core.edge.adapters.harness.pi.bindings.errors import PiModelBindingError

            raise PiModelBindingError(codes.MODEL_AUTH_UNAVAILABLE, "authorize", "unreadable")
        return launch

    def _make_python_process(
        self,
        spec: HarnessLaunchSpec,
        *,
        on_created: Callable[[ManagedHarnessProcess], None] | None = None,
    ) -> "PythonHarnessProcess":
        """Build the Jev worker with one identity and one complete env."""

        channel = self._worker_channel_for(spec)
        complete_launch = self._complete_launch_for(spec, channel)
        if complete_launch is None or complete_launch.model_execution is None:
            raise HarnessStartError("jev", (), "decision model binding is required")
        return PythonHarnessProcess(
            spec,
            worker_channel=channel,
            command=spec.command or None,
            complete_launch=complete_launch,
            logger=None,
            on_turn_completed=self._turn_completed_observer,
            on_created=on_created,
            delivery_gate=self._python_delivery_gate,
        )

    def start(self, spec: HarnessLaunchSpec) -> ManagedHarnessProcess:
        return self.start_with_observer(spec, None)

    def start_with_observer(
        self,
        spec: HarnessLaunchSpec,
        on_created: Callable[[ManagedHarnessProcess], None] | None,
    ) -> ManagedHarnessProcess:
        if spec.harness == WORKER_HARNESS:
            return self._start_python_worker(spec, on_created)
        return self._start_interactive(self._connectors.get(spec.harness), spec, on_created)

    def _start_interactive(
        self,
        connector: InteractiveConnector | None,
        spec: HarnessLaunchSpec,
        on_created: Callable[[ManagedHarnessProcess], None] | None,
    ) -> ManagedHarnessProcess:
        if spec.model_binding is not None and (spec.model_provider is not None or spec.model is None):
            raise _interactive_key_refusal(spec)
        if connector is None:
            raise InteractiveHarnessStartError(
                codes.TERMINAL_HOST_UNAVAILABLE, spec,
                "the terminal for this harness is unavailable",
            )

        channel = self._worker_channel_for(spec)
        if spec.harness == "external":
            process = connector(spec, channel, None, {})
            self._notify_created(process, on_created)
            return process
        launch = self._complete_launch_for(spec, channel)
        if launch is not None and launch.grants:
            raise _interactive_key_refusal(spec)
        environment = (self._legacy_env or {}) if launch is None else launch.environment.for_exec()
        if _has_interactive_credentials(environment):
            raise _interactive_key_refusal(spec)
        try:
            projected = project_interactive_environment(environment, include_runtime=launch is not None)
        except ValueError:
            raise _interactive_key_refusal(spec) from None
        context = getattr(launch, 'runtime_context', None)
        if context is not None:
            projected.update(agent_git_environment(context.environment()))
        try:
            if launch is None:
                process = connector(spec, channel, None, projected)
            else:
                complete = type(launch.environment)(tuple(sorted(projected.items())))
                process = connector(spec, channel, replace(launch, environment=complete), {})
        except Exception as error:
            if shutil.which(spec.resolved_command((spec.harness,))[0]) is not None:
                raise
            raise InteractiveHarnessStartError(
                codes.HARNESS_BINARY_MISSING, spec,
                f"{spec.harness} binary not found on PATH; install it (or fix PATH) before starting a {spec.harness} connector",
            ) from error
        warnings = no_proxy_warnings(environment)
        if warnings:
            process.startup_warnings = (*process.startup_warnings, *warnings)
        self._notify_created(process, on_created)
        return process

    @staticmethod
    def _notify_created(
        process: ManagedHarnessProcess,
        on_created: Callable[[ManagedHarnessProcess], None] | None,
    ) -> None:
        if on_created is None:
            return
        try:
            on_created(process)
        except BaseException as error:
            try:
                process.stop()
            except BaseException as stop_error:
                error.add_note(f"Could not stop the worker after observation failed: {stop_error}")
            raise

    def _start_python_worker(
        self,
        spec: HarnessLaunchSpec,
        on_created: Callable[[ManagedHarnessProcess], None] | None,
    ) -> ManagedHarnessProcess:
        if self._python_worker_uses_observer:
            observer = None if on_created is None else partial(self._notify_created, on_created=on_created)
            process = self._python_worker_factory(spec, on_created=observer)
        else:
            process = self._python_worker_factory(spec)
            self._notify_created(process, on_created)
        wait_ready = getattr(process, "wait_ready", None)
        if not callable(wait_ready) or not wait_ready(timeout=PYTHON_WORKER_STARTUP_TIMEOUT_SECONDS_DEFAULT):
            process.stop()
            detail = getattr(process, "last_error", None)
            raise HarnessStartError(spec.harness, spec.command, str(detail or "python worker did not become ready"))
        return process
