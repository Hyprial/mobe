"""Daemon-compatible harness launcher composition."""

from __future__ import annotations

import os
from collections.abc import Callable, Collection, Mapping
from contextlib import AbstractContextManager
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

from mobe.error import codes
from mobe.kernel import ManagedHarnessProcess
from mobe.kernel import HarnessLaunchSpec

if TYPE_CHECKING:
    from mobe.kernel import ActorHost

from mobe.core.edge.adapters.harness.agent_sdk  import ClaudeAgentSdkProcess
from mobe.core.edge.adapters.harness.agy import AgyAcpProcess
from mobe.core.edge.adapters.harness.agy.protocol import ACP_REQUEST_TIMEOUT_SECONDS_DEFAULT
from mobe.core.runtime.harness.model_provider import agy_provider_environment
from mobe.kernel import START_TIMEOUT_SECONDS_DEFAULT
from mobe.core.runtime.harness.capabilities  import CapabilitySupport, support
from mobe.kernel import SupportLevel
from mobe.kernel import Capability
from mobe.core.edge.adapters.harness.codex.app_server  import (
    APP_SERVER_STARTUP_TIMEOUT_SECONDS_DEFAULT,
    )
from mobe.core.edge.adapters.harness.codex.client  import (
    CodexAppServerProcess,
    )
from mobe.core.runtime.harness.protocol.common  import HarnessStartError
from mobe.core.runtime.ports.interface import DeliveryEnqueueGate, PI_CONNECTION_KEY_ENV
from mobe.core.edge.adapters.harness.pi.rpc_process import (
    PI_RPC_STARTUP_TIMEOUT_SECONDS_DEFAULT,
    PiRpcProcess,
)
from mobe.core.runtime.harness.streaming.protocol import TurnFailureSpecObserver
from mobe.core.edge.adapters.harness.python_worker  import (
    PYTHON_WORKER_STARTUP_TIMEOUT_SECONDS_DEFAULT,
    PythonHarnessProcess,
)
from mobe.core.runtime.harness.streaming.protocol  import TurnCompletedObserver
from mobe.identity import ChildEnvironmentLaunch
from mobe.identity import AgentRuntimeContext
from .interactive_env import project_interactive_environment
from .native_auth import native_auth_observer
from mobe.core.runtime.agent.model_routes.connection import BoundChildEnvironmentLaunch
from mobe.core.runtime.harness.worker_channel  import WorkerChannel

WorkerChannelFactory = Callable[[HarnessLaunchSpec], WorkerChannel | None]

#: P1b B1: (spec, worker channel) → the complete child environment launch.
#: Returning ``None`` keeps the carrier's legacy env handling; raising fails
#: the worker start loudly (no ambient fallback exists by construction).
ChildEnvironmentFactory = Callable[
    [HarnessLaunchSpec, WorkerChannel], "ChildEnvironmentLaunch | None"
]
RuntimeLaunchCustody = Callable[
    [AgentRuntimeContext], AbstractContextManager[None]
]
InteractiveConnector = Callable[
    [HarnessLaunchSpec, WorkerChannel | None, ChildEnvironmentLaunch | None, Mapping[str, str]],
    ManagedHarnessProcess,
]
LaunchMode = Literal["headless", "interactive"]

_INTERACTIVE_HARNESSES = ("claude", "pi", "codex")
_CREDENTIAL_SUFFIXES = ("API_KEY", "APIKEY", "_TOKEN", "SECRET_KEY", "_PASSWORD")


class StartDependency(Protocol):
    """Something a headless start needs that may take longer than a start."""

    def prepare(
        self, wait_seconds: float, before_download: Callable[[str], bool] | None = None
    ) -> bool: ...

    def renew(self) -> None: ...

    def close(self, timeout: float) -> bool: ...


class InteractiveHarnessStartError(HarnessStartError):
    """An interactive launch refusal carrying a stable wire code."""

    def __init__(self, code: str, spec: HarnessLaunchSpec, reason: str) -> None:
        super().__init__(spec.harness, (), reason)
        self.code = code


def _has_interactive_credentials(environment: Mapping[str, str]) -> bool:
    return any(
        value and (name.upper() == PI_CONNECTION_KEY_ENV or name.upper().endswith(_CREDENTIAL_SUFFIXES))
        for name, value in environment.items()
    )


def _interactive_key_refusal(spec: HarnessLaunchSpec) -> InteractiveHarnessStartError:
    return InteractiveHarnessStartError(
        codes.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED,
        spec,
        "interactive launches require native authentication or a gateway without an injected key",
    )

# Mechanisms whose HEADLESS_EXEC entry gives a managed streaming process
# (Agent SDK, pi RPC mode, and Codex app-server).
_STREAMING_MECHANISMS = frozenset(
    {"agent_sdk", "rpc", "app_server", "python_worker", "acp"}
)


def _headless_exec(harness: str) -> CapabilitySupport | None:
    """The declared HEADLESS_EXEC support, or None when undeclared/omitted."""

    try:
        return support(harness, headless=True, capability=Capability.HEADLESS_EXEC)
    except KeyError:
        return None


def is_streaming_spec(spec: HarnessLaunchSpec) -> bool:
    """True when the default launcher gives this spec a streaming process."""

    declared = _headless_exec(spec.harness)
    return bool(
        spec.headless
        and declared is not None
        and declared.level is SupportLevel.NATIVE
        and declared.mechanism in _STREAMING_MECHANISMS
    )


class HarnessLauncher:
    """Daemon launcher with injectable interactive connectors.

    A connector receives the spec, its worker channel, a projected launch,
    and a gateway-only environment when there is no resolved launch.
    """

    def __init__(
        self,
        *,
        env: Mapping[str, str] | None = None,
        codex_startup_timeout_seconds: float = (
            APP_SERVER_STARTUP_TIMEOUT_SECONDS_DEFAULT
        ),
        agy_request_timeout_seconds: float = ACP_REQUEST_TIMEOUT_SECONDS_DEFAULT,
        last_session_id_reader: Callable[[HarnessLaunchSpec], str | None] | None = None,
        agent_sdk_factory: Callable[[HarnessLaunchSpec], ManagedHarnessProcess]
        | None = None,
        pi_rpc_factory: Callable[[HarnessLaunchSpec], ManagedHarnessProcess]
        | None = None,
        codex_app_server_factory: Callable[
            [HarnessLaunchSpec], ManagedHarnessProcess
        ]
        | None = None,
        python_worker_factory: Callable[[HarnessLaunchSpec], ManagedHarnessProcess]
        | None = None,
        acp_factory: Callable[[HarnessLaunchSpec], ManagedHarnessProcess]
        | None = None,
        worker_channel_factory: WorkerChannelFactory | None = None,
        child_environment_factory: "ChildEnvironmentFactory | None" = None,
        runtime_launch_custody: "RuntimeLaunchCustody | None" = None,
        state_dir: Path | None = None,
        daemon_epoch: str | None = None,
        turn_failure_observer: TurnFailureSpecObserver | None = None,
        turn_completed_observer: TurnCompletedObserver | None = None,
        process_observer: Callable[[HarnessLaunchSpec, ManagedHarnessProcess], None]
        | None = None,
        actor_host: ActorHost | None = None,
        actor_host_fallback: Callable[[], object] | None = None,
        interactive_connectors: Mapping[str, InteractiveConnector] | None = None,
        agent_sdk_dependency: StartDependency | None = None,
        python_delivery_gate: DeliveryEnqueueGate,
        recorded_codex_versions: Collection[str] | Callable[[], Collection[str]],
    ) -> None:
        del state_dir
        self._last_session_id_reader = last_session_id_reader
        self._agent_sdk_dependency = agent_sdk_dependency
        self._python_delivery_gate = python_delivery_gate
        self._recorded_codex_versions = recorded_codex_versions
        # P7: every managed process this launcher builds takes its turn-pump
        # cells from the daemon's one host instead of starting an engine per
        # session. Standalone launchers (tests/tools) leave it None and keep
        # the custody private-host fallback.
        self._actor_host = actor_host
        self._actor_host_fallback = actor_host_fallback
        self._codex_startup_timeout_seconds = codex_startup_timeout_seconds
        self._agy_request_timeout_seconds = agy_request_timeout_seconds
        # Absent a factory the worker channel is None, so the managed worker
        # keeps its pre-fix ambient configuration; only a daemon that wires the
        # factory gives each worker its own canonical Harness identity.
        self._worker_channel_factory = worker_channel_factory
        # P1b B1: per-worker complete child environment (resolver →
        # LaunchSpec private values → build_complete_child_environment).
        self._child_environment_factory = child_environment_factory
        self._runtime_launch_custody = runtime_launch_custody
        self._legacy_env = env
        self._daemon_epoch = daemon_epoch
        # provider_auth's coordinator, when the daemon wires one; passed
        # through to every managed streaming runtime that can report a
        # model-vendor failed turn.
        self._turn_failure_observer = turn_failure_observer
        self._turn_completed_observer = turn_completed_observer
        self._process_observer = process_observer
        self._agent_sdk_uses_observer = agent_sdk_factory is None
        self._agent_sdk_factory = agent_sdk_factory or self._make_agent_sdk_process
        self._pi_rpc_factory = pi_rpc_factory or self._make_pi_process
        self._codex_app_server_factory = (
            codex_app_server_factory or self._make_codex_process
        )
        self._python_worker_uses_observer = python_worker_factory is None
        self._python_worker_factory = python_worker_factory or self._make_python_process
        self._acp_factory = acp_factory or self._make_agy_process
        connectors = interactive_connectors or {}
        self._dispatch: dict[
            tuple[str, LaunchMode],
            Callable[[HarnessLaunchSpec, Callable[[ManagedHarnessProcess], None] | None], ManagedHarnessProcess],
        ] = {
            ("claude", "headless"): self._start_agent_sdk,
            ("pi", "headless"): self._start_pi_rpc,
            ("codex", "headless"): self._start_codex_app_server,
            ("agy", "headless"): self._start_agy_acp,
            ("jev", "headless"): self._start_python_worker,
        }
        for harness in _INTERACTIVE_HARNESSES:
            self._dispatch[harness, "interactive"] = partial(
                self._start_interactive, connectors.get(harness)
            )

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
        if ((spec.harness in ('agy', 'jev') and spec.headless or spec.harness in ('claude', 'pi', 'codex'))
                and spec.model_binding is not None
                and isinstance(launch, ChildEnvironmentLaunch) and launch.model_execution is not None
                and launch.model_execution.model_id == spec.model and spec.model_provider is None):
            return launch
        if spec.model_binding is not None and (
            not isinstance(launch, BoundChildEnvironmentLaunch) or launch.model_binding is None
        ):
            from mobe.error import codes
            from mobe.core.edge.adapters.harness.pi.bindings.errors import PiModelBindingError

            raise PiModelBindingError(codes.MODEL_AUTH_UNAVAILABLE, "authorize", "unreadable")
        return launch

    def _make_agent_sdk_process(
        self,
        spec: HarnessLaunchSpec,
        *,
        on_created: Callable[[ManagedHarnessProcess], None] | None = None,
    ) -> "ClaudeAgentSdkProcess":
        """ONE channel mint, ONE environment from that channel (B2)."""

        channel = self._worker_channel_for(spec)
        launch = self._complete_launch_for(spec, channel)
        return ClaudeAgentSdkProcess(
            spec,
            env=self._legacy_env if launch is None else None,
            worker_channel=channel,
            complete_launch=launch,
            on_turn_failure_for_spec=self._turn_failure_observer,
            on_turn_completed=native_auth_observer(launch, self._turn_completed_observer),
            runtime_launch_custody=self._runtime_launch_custody,
            last_session_id=(
                self._last_session_id_reader(spec)
                if self._last_session_id_reader is not None else None
            ),
            actor_host=self._actor_host,
            actor_host_fallback=self._actor_host_fallback,
            on_created=on_created,
        )

    def _make_codex_process(self, spec: HarnessLaunchSpec) -> "CodexAppServerProcess":
        """ONE channel mint, ONE environment from that channel (B2)."""

        channel = self._worker_channel_for(spec)
        launch = self._complete_launch_for(spec, channel)
        return CodexAppServerProcess(
            spec,
            env=self._legacy_env if launch is None else None,
            worker_channel=channel,
            command=spec.resolved_command(("codex",)),
            complete_launch=launch,
            on_turn_failure_for_spec=self._turn_failure_observer,
            on_turn_completed=native_auth_observer(launch, self._turn_completed_observer),
            runtime_launch_custody=self._runtime_launch_custody,
            actor_host=self._actor_host,
            actor_host_fallback=self._actor_host_fallback,
            recorded_codex_versions=self._recorded_codex_versions,
        )

    def _make_pi_process(self, spec: HarnessLaunchSpec) -> "PiRpcProcess":
        """Build one pi worker: ONE channel mint, ONE environment built from
        that same channel.

        The complete environment and the carrier must share the identical
        worker identity — minting the channel twice would bind the env to
        one session ref and the bridge to another (B1: found live as a
        double-mint in this wiring; the restore-isolation e2e caught it).
        A factory refusing (raising) fails the start loudly — there is no
        ambient fallback path by construction.
        """

        channel = self._worker_channel_for(spec)
        complete_launch = self._complete_launch_for(spec, channel)
        env = self._legacy_env if complete_launch is None else None
        return PiRpcProcess(
            spec,
            env=env,
            worker_channel=channel,
            command=spec.resolved_command(("pi",)),
            complete_launch=complete_launch,
            **({"model_binding": complete_launch.model_binding}
               if isinstance(complete_launch, BoundChildEnvironmentLaunch) else {}),
            on_turn_failure_for_spec=self._turn_failure_observer,
            on_turn_completed=native_auth_observer(complete_launch, self._turn_completed_observer),
            runtime_launch_custody=self._runtime_launch_custody,
            actor_host=self._actor_host,
            actor_host_fallback=self._actor_host_fallback,
        )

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

    def _make_agy_process(self, spec: HarnessLaunchSpec) -> "AgyAcpProcess":
        """Build one agy ACP worker from one channel and its complete environment."""

        channel = self._worker_channel_for(spec)
        complete_launch = self._complete_launch_for(spec, channel)
        base_env = (
            complete_launch.environment.for_exec()
            if complete_launch is not None
            else {**os.environ, **(self._legacy_env or {})}
        )
        agy_provider_environment(
            spec,
            base_env,
            allow_legacy_home_fallback=complete_launch is None,
        )
        return AgyAcpProcess(
            spec,
            env=self._legacy_env if complete_launch is None else None,
            worker_channel=channel,
            command=spec.resolved_command(("agy",)),
            complete_launch=complete_launch,
            request_timeout_seconds=self._agy_request_timeout_seconds,
            on_turn_failure_for_spec=self._turn_failure_observer,
            on_turn_completed=native_auth_observer(
                complete_launch, self._turn_completed_observer
            ),
            runtime_launch_custody=self._runtime_launch_custody,
            actor_host=self._actor_host,
            actor_host_fallback=self._actor_host_fallback,
        )

    def prepare_start(
        self,
        spec: HarnessLaunchSpec,
        wait_seconds: float,
        before_download: Callable[[str], bool] | None = None,
    ) -> bool:
        """Prepare what ``spec`` needs before its start is timed.

        Returns whether the caller had to wait.  A dependency that is not ready
        in time raises an error marked ``start_deferred``.  ``before_download``
        is asked before a download runs for this start.
        """

        dependency = self._start_dependency(spec)
        return dependency is not None and dependency.prepare(wait_seconds, before_download)

    def renew_preparation(self, spec: HarnessLaunchSpec) -> None:
        """Let a start by the user try again what has finally failed."""

        dependency = self._start_dependency(spec)
        if dependency is not None:
            dependency.renew()

    def _start_dependency(self, spec: HarnessLaunchSpec) -> StartDependency | None:
        needed = spec.harness == "claude" and spec.headless
        return self._agent_sdk_dependency if needed else None

    def close_preparation(self, timeout: float) -> None:
        """Stop a running preparation and wake the starts that wait for it."""

        if self._agent_sdk_dependency is not None:
            self._agent_sdk_dependency.close(timeout)

    def start(self, spec: HarnessLaunchSpec) -> ManagedHarnessProcess:
        return self.start_with_observer(spec, None)

    def start_with_observer(
        self,
        spec: HarnessLaunchSpec,
        on_created: Callable[[ManagedHarnessProcess], None] | None,
    ) -> ManagedHarnessProcess:
        process = self._start_process(spec, on_created)
        if self._process_observer is not None:
            self._notify_created(process, partial(self._process_observer, spec))
        return process

    def _start_process(
        self,
        spec: HarnessLaunchSpec,
        on_created: Callable[[ManagedHarnessProcess], None] | None,
    ) -> ManagedHarnessProcess:
        mode: LaunchMode = "headless" if spec.headless else "interactive"
        start = self._dispatch.get((spec.harness, mode))
        if start is not None:
            return start(spec, on_created)
        if not spec.headless:
            raise InteractiveHarnessStartError(
                codes.UNSUPPORTED, spec, "interactive launch is unsupported for this harness; use headless mode in the CLI"
            )
        raise HarnessStartError(
            spec.harness,
            (),
            "daemon only starts headless harnesses "
            "(claude, pi, codex, jev, agy); "
            "interactive sessions are started by the CLI",
        )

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
                "interactive connector is unavailable; use headless mode or the legacy interactive CLI",
            )

        channel = self._worker_channel_for(spec)
        launch = self._complete_launch_for(spec, channel)
        if launch is not None and (
            launch.grants
            or (isinstance(launch, BoundChildEnvironmentLaunch) and launch.model_binding is not None)
        ):
            raise _interactive_key_refusal(spec)
        environment = (self._legacy_env or {}) if launch is None else launch.environment.for_exec()
        if _has_interactive_credentials(environment):
            raise _interactive_key_refusal(spec)
        try:
            projected = project_interactive_environment(environment, include_runtime=launch is not None,
                                                        logical_gateway=getattr(launch, 'model_execution', None) is not None)
        except ValueError:
            raise _interactive_key_refusal(spec) from None
        if launch is None:
            process = connector(spec, channel, None, projected)
        else:
            complete = type(launch.environment)(tuple(sorted(projected.items())))
            process = connector(spec, channel, replace(launch, environment=complete), {})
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

    def _start_agent_sdk(
        self,
        spec: HarnessLaunchSpec,
        on_created: Callable[[ManagedHarnessProcess], None] | None,
    ) -> ManagedHarnessProcess:
        if self._agent_sdk_uses_observer:
            process = self._agent_sdk_factory(spec, on_created=on_created)
        else:
            process = self._agent_sdk_factory(spec)
            self._notify_created(process, on_created)
        wait_ready = getattr(process, "wait_ready", None)
        if not callable(wait_ready) or not wait_ready(timeout=START_TIMEOUT_SECONDS_DEFAULT):
            failure = process.creation_observer_error if isinstance(process, ClaudeAgentSdkProcess) else None
            if failure is not None:
                try:
                    process.stop()
                except BaseException as stop_error:
                    failure.add_note(f"Could not stop the SDK wrapper: {stop_error}")
                raise failure from None
            detail = getattr(process, "last_error", None)
            process.stop()
            raise HarnessStartError(
                "claude", spec.command, str(detail or "Claude SDK worker did not become ready")
            )
        return process

    def _start_pi_rpc(
        self,
        spec: HarnessLaunchSpec,
        on_created: Callable[[ManagedHarnessProcess], None] | None,
    ) -> ManagedHarnessProcess:
        """Only P2 Pi workers require an SDK readiness acknowledgement."""

        process = self._pi_rpc_factory(spec)
        self._notify_created(process, on_created)
        wait_ready = getattr(process, "wait_ready", None)
        if not getattr(process, "p2_managed", False):
            return process
        if not callable(wait_ready) or not wait_ready(timeout=PI_RPC_STARTUP_TIMEOUT_SECONDS_DEFAULT):
            process.stop()
            detail = getattr(process, "last_error", None)
            failure = getattr(process, "last_failure", None)
            if isinstance(failure, Exception) and getattr(failure, "permanent_start_failure", False):
                raise failure
            raise HarnessStartError("pi", spec.command, str(detail or "pi RPC worker did not become ready"))
        return process

    def _start_codex_app_server(
        self,
        spec: HarnessLaunchSpec,
        on_created: Callable[[ManagedHarnessProcess], None] | None,
    ) -> ManagedHarnessProcess:
        process = self._codex_app_server_factory(spec)
        self._notify_created(process, on_created)
        wait_ready = getattr(process, "wait_ready", None)
        if not callable(wait_ready) or not wait_ready(timeout=self._codex_startup_timeout_seconds):
            process.stop()
            detail = getattr(process, "last_error", None)
            raise HarnessStartError("codex", (), str(detail or "app-server did not become ready"))
        return process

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

    def _start_agy_acp(
        self,
        spec: HarnessLaunchSpec,
        on_created: Callable[[ManagedHarnessProcess], None] | None,
    ) -> ManagedHarnessProcess:
        process = self._acp_factory(spec)
        self._notify_created(process, on_created)
        wait_ready = getattr(process, "wait_ready", None)
        if not callable(wait_ready) or not wait_ready(timeout=self._agy_request_timeout_seconds):
            process.stop()
            detail = getattr(process, "last_error", None)
            failure = getattr(process, "last_failure", None)
            if isinstance(failure, Exception) and getattr(failure, "permanent_start_failure", False):
                raise failure
            raise HarnessStartError("agy", spec.command, str(detail or "agy ACP worker did not become ready"))
        return process
