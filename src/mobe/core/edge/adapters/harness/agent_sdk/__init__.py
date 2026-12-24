"""Long-lived Claude Agent SDK streaming process owned by the harness layer.

Decision record (W2B-3 manysys sweep, 2026-11-21):
- Eliminated all business-layer os.name branches and the explicit Windows
  launch refusal in IsolatedAgentSdkClient.__aenter__.
- Process-group construction, executable suffix/mode checks, child session
  creation, and forced group drain delegate uniformly to mobe.kernel /
  manysys primitives (create_owned_process_group, is_windows_owned_process_group,
  spawn_kwargs, file_modes_are_significant).

Missing sessions (#2542): Claude writes no transcript before the first prompt,
so ``resume`` of a session that never had a turn fails. A saved session is
replaced by a new one, once per process, only when Claude itself answers that it
has no such conversation and the launch's own ``projects`` directory reads
cleanly without the transcript. An explicit ``--resume`` never gets here
without a transcript: the lifecycle refuses it before anything starts.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import sys
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self
from uuid import uuid4

from mobe.core.runtime.ports.interface import (
    PROCESS_FORCE_JOIN_SECONDS,
    AgentRuntimeContext,
    ChildEnvironmentLaunch,
    ProgressObservation,
    TurnClient,
    TurnClientFactory,
    TurnCompletedObserver,
    TurnFailureSpecObserver,
    WorkerChannel,
    claude_provider_environment,
    is_user_named_session,
    summarize_stderr,
    whitelist_replacement_environment,
)
from mobe.kernel import (
    HarnessLaunchSpec,
    OwnedProcessGroup,
    create_owned_process_group,
    is_windows_owned_process_group,
    manysys,
    spawn_kwargs,
)
from mobe.kernel import Logger

if TYPE_CHECKING:
    from mobe.kernel import ActorHost

from mobe.core.edge.adapters.harness.claude.runtime  import (
    CLAUDE_RUNTIME_ENVIRONMENT,
    ClaudeRuntimeError,
    prepare_claude_runtime_context,
    validate_claude_auth_environment,
    validate_legacy_claude_auth,
)
from mobe.core.runtime.harness.streaming.process  import (
    StreamingTurnProcess,
    )
from .missing_session import RECORD_NAME, claude_answered_missing, replace_session, transcript_is_absent
from .readiness import observe_readiness, startup_stderr_tail
from .sdk_cache import choose_sdk_cache, sdk_is_missing, sdk_not_downloaded_text, settled

# The turn-client seam predates the shared pump under these names; retain
# them so existing composition and tests keep one import path.
AgentSdkClient = TurnClient
ClientFactory = TurnClientFactory
AGENT_SDK_VERSION = "0.2.178"
_RUNTIME_CONTEXT_MODE_ENV = "MOBE_AGENT_SDK_RUNTIME_CONTEXT_MODE"
_P2_RUNTIME_CONTEXT_MODE = "agent-home-p2"


def _launch_runtime_context(
    worker_channel: WorkerChannel | None,
    complete_launch: "ChildEnvironmentLaunch | None",
) -> AgentRuntimeContext | None:
    """Return the one P22 context shared by channel and complete launch.

    A P2 launch must carry the same object at both boundaries. A one-sided or
    mismatched context is never treated as legacy.
    """

    channel_context = (
        worker_channel.runtime_context if worker_channel is not None else None
    )
    launch_context = (
        complete_launch.runtime_context if complete_launch is not None else None
    )
    if (channel_context is None) != (launch_context is None):
        raise ValueError(
            "Claude runtime context must be present on both the worker channel "
            "and complete child launch"
        )
    if channel_context is not None and channel_context is not launch_context:
        raise ValueError("Claude worker channel and child launch contexts differ")
    if channel_context is not None and worker_channel is not None:
        if channel_context.actor != worker_channel.actor:
            raise ValueError("Claude runtime context actor differs from worker channel")
    return channel_context


def _validate_runtime_context_environment(
    context: AgentRuntimeContext, environment: Mapping[str, str]
) -> None:
    """Consume P22 roots/environment without deriving or rewriting them."""

    roots = context.roots
    for label, root in (
        ("projection", roots.projection_root),
        ("native", roots.native_root),
        ("session", roots.session_root),
    ):
        if not Path(root).is_absolute():
            raise ValueError(f"Claude {label} root must be absolute")
    runtime_environment = context.environment()
    for name, value in runtime_environment.items():
        if environment.get(name) != value:
            raise ValueError(
                f"Claude complete child environment does not match runtime "
                f"context for {name}"
            )
    if environment.get("CLAUDE_CONFIG_DIR") != str(roots.native_root):
        raise ValueError("Claude config directory differs from runtime native root")


def _validated_claude_launch_environment(
    spec: HarnessLaunchSpec,
    *,
    env: Mapping[str, str] | None,
    worker_channel: WorkerChannel | None,
    complete_launch: "ChildEnvironmentLaunch | None",
) -> tuple[AgentRuntimeContext | None, dict[str, str], dict[str, str]]:
    """Resolve and validate auth before a managed SDK process can start."""

    if complete_launch is not None and env is not None:
        raise ValueError(
            "complete child environment cannot be combined with a partial env mapping"
        )
    runtime_context = _launch_runtime_context(worker_channel, complete_launch)
    if complete_launch is not None:
        base_environment = complete_launch.environment.for_exec()
    else:
        base_environment = whitelist_replacement_environment(os.environ, env or {})
    if runtime_context is not None:
        _validate_runtime_context_environment(runtime_context, base_environment)
    if getattr(complete_launch, 'model_execution', None) is not None:
        from mobe.core.edge.adapters.harness.claude.interface import gateway_environment

        base_environment, provider = gateway_environment(spec, complete_launch, base_environment)
        return runtime_context, base_environment, provider
    if runtime_context is not None:
        prepare_claude_runtime_context(runtime_context)
        base_environment = {
            **base_environment,
            **CLAUDE_RUNTIME_ENVIRONMENT,
        }
        config_root = base_environment.get("CLAUDE_CONFIG_DIR")
        if not config_root or not Path(config_root).is_absolute():
            raise ValueError(
                "Claude agent config requires an absolute CLAUDE_CONFIG_DIR "
                "from the complete child environment"
            )
        if base_environment.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY") != "1":
            raise ValueError(
                "Claude agent config requires CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 "
                "in the complete child environment"
            )
    provider_environment = claude_provider_environment(
        spec,
        base_environment,
        allow_legacy_home_fallback=runtime_context is None,
    )
    source = "missing"
    try:
        combined = {**base_environment, **provider_environment}
        if runtime_context is not None:
            validate_claude_auth_environment(runtime_context.roots.native_root, combined)
            source = "env-grant" if any(combined.get(name) for name in (
                "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
            )) else "agent-native"
        elif complete_launch is not None:
            source = validate_legacy_claude_auth(combined)
            base_environment["CLAUDE_CONFIG_DIR"] = combined["CLAUDE_CONFIG_DIR"]
    except ClaudeRuntimeError:
        source = "missing"
        raise
    finally:
        if worker_channel is not None and complete_launch is not None:
            Logger.worker(worker_channel.state_dir, runtime="claude", name=spec.name).info(
                "worker.claude.credential_source", credentialSource=source,
                actor=complete_launch.actor,
                runtimeMode="p2" if runtime_context is not None else "legacy",
            )
    proof = getattr(complete_launch, "native_auth_launch", None)
    if proof is not None:
        proof.select(Path(combined["CLAUDE_CONFIG_DIR"]) if source == "agent-native" else None)
    return runtime_context, base_environment, provider_environment


def _sdk_process_group() -> OwnedProcessGroup:
    return create_owned_process_group(label="Claude SDK")


def _option_value(args: tuple[str, ...], option: str) -> str | None:
    for index, value in enumerate(args):
        if value == option and index + 1 < len(args):
            return args[index + 1]
        prefix = f"{option}="
        if value.startswith(prefix):
            return value[len(prefix) :]
    return None


def _extra_args(args: tuple[str, ...]) -> dict[str, str | None]:
    """Translate ordinary CLI flags into the SDK's explicit passthrough map."""

    result: dict[str, str | None] = {}
    index = 0
    while index < len(args):
        value = args[index]
        if not value.startswith("--"):
            index += 1
            continue
        name, separator, inline = value[2:].partition("=")
        if name in {"model", "session-id", "resume"}:
            index += 1 if separator else 2
            continue
        if separator:
            result[name] = inline
            index += 1
        elif index + 1 < len(args) and not args[index + 1].startswith("--"):
            result[name] = args[index + 1]
            index += 2
        else:
            result[name] = None
            index += 1
    return result


def _sdk_worker_interpreter() -> str | None:
    """The interpreter uv must build the isolated SDK environment from.

    Without an explicit request uv elects an interpreter from the *worker's*
    environment: the isolated agent HOME/XDG (so no managed installation is
    registered), a PATH whose first ``python3`` can be older than the SDK's
    3.10 floor, and a cwd that need not be a project.  2026-10-16: that
    election picked Python 3.9 and the pinned release failed to resolve.  The
    interpreter already running mobe is the one Python whose version is
    guaranteed to satisfy the SDK, so it is requested by absolute path.
    ``None`` means the path is unusable and uv keeps its historical
    discovery, which is better than refusing to launch at all.
    """

    executable = sys.executable
    if not executable or not os.path.isabs(executable):
        return None
    if not os.path.isfile(executable) or (
        manysys.file_modes_are_significant() and not os.access(executable, os.X_OK)
    ):
        return None
    return executable


def sdk_worker_command(
    *, uv_executable: str | None = None, cache_dir: Path | None = None
) -> tuple[str, ...]:
    bundled = os.environ.get("MOBE_BUNDLED_SDK_BOOTSTRAP")
    if bundled is not None:
        entry = Path(bundled)
        if not entry.is_absolute() or not entry.is_file():
            raise RuntimeError(
                "Bundled SDK bootstrap must be an existing absolute file"
            )
        return (sys.executable, "-I", "-S", "-B", str(entry))
    uv = uv_executable or shutil.which("uv")
    if uv is None:
        uv_name = "uv" if manysys.file_modes_are_significant() else "uv.exe"
        user_uv = Path.home() / ".local" / "bin" / uv_name
        if user_uv.is_file() and (
            not manysys.file_modes_are_significant() or os.access(user_uv, os.X_OK)
        ):
            uv = str(user_uv)
    if uv is None:
        raise RuntimeError("uv is required to launch the isolated Claude Agent SDK")
    worker = Path(__file__).with_name("_agent_sdk_worker.py")
    interpreter = _sdk_worker_interpreter()
    # A separate argv element, never a shell string: an interpreter path
    # containing spaces must reach uv unsplit.  With no usable interpreter the
    # pair is empty and uv keeps its own discovery.  The command is assembled in
    # one returned tuple on purpose: `tests/support/ci` reads this argv
    # statically to inventory download sites, and it resolves a returned literal
    # but not an augmented assignment, so building the list incrementally would
    # hide this uv fetch from that inventory.
    pinned = ("--python", interpreter) if interpreter is not None else ()
    shared_cache = () if cache_dir is None else ("--cache-dir", str(cache_dir))
    return (
        uv,
        "run",
        "--isolated",
        "--no-project",
        *shared_cache,
        "--with",
        f"claude-agent-sdk=={AGENT_SDK_VERSION}",
        *pinned,
        "python",
        str(worker),
    )


@dataclass(frozen=True, slots=True)
class _WireResult:
    result: str
    is_error: bool = False


class _SdkCreationObserverError(RuntimeError):
    """Carry a failed creation observer through the SDK readiness thread."""

    permanent_start_failure = True

    def __init__(self, error: BaseException) -> None:
        super().__init__(str(error))
        self.error = error


class IsolatedAgentSdkClient:
    """Agent SDK client facade backed by a dependency-isolated worker process."""

    def __init__(
        self,
        spec: HarnessLaunchSpec,
        *,
        env: Mapping[str, str] | None = None,
        uv_executable: str | None = None,
        worker_command: Sequence[str] | None = None,
        worker_channel: WorkerChannel | None = None,
        logger: Logger | None = None,
        startup_timeout_seconds: float = 300.0,
        session_id: str | None = None,
        resume: str | None = None,
        last_session_id: str | None = None,
        on_session_established: Callable[[str], None] | None = None,
        on_created: Callable[[], None] | None = None,
        on_missing_session: Callable[[Mapping[str, str], str], tuple[str, str]] | None = None,
        process_group: OwnedProcessGroup | None = None,
        complete_launch: "ChildEnvironmentLaunch | None" = None,
        runtime_launch_custody: (
            Callable[[AgentRuntimeContext], AbstractContextManager[None]] | None
        ) = None,
    ) -> None:
        if session_id is not None and resume is not None:
            raise ValueError("session_id and resume are mutually exclusive")
        self.spec = spec
        self._process_group = (
            process_group if process_group is not None else _sdk_process_group()
        )
        self._job_owned = is_windows_owned_process_group(self._process_group)
        self._on_session_established = on_session_established
        self._on_created = on_created
        self._on_missing_session = on_missing_session
        self._last_session_id = last_session_id
        sdk_cache = (
            worker_channel.mobe_home / "state" / "xdg" / "cache" / "uv"
            if worker_channel is not None
            else None
        )
        self.command = (
            tuple(worker_command)
            if worker_command
            else sdk_worker_command(
                uv_executable=uv_executable, cache_dir=sdk_cache
            )
        )
        self._complete_launch = complete_launch
        runtime_context, base_environment, provider_environment = (
            _validated_claude_launch_environment(
                spec,
                env=env,
                worker_channel=worker_channel,
                complete_launch=complete_launch,
            )
        )
        self._runtime_context = runtime_context
        self._runtime_launch_custody = runtime_launch_custody
        self.options: dict[str, Any] = {
            "cwd": spec.cwd,
            "model": spec.model or _option_value(spec.args, "--model"),
            "extraArgs": _extra_args(spec.args),
        }
        if getattr(complete_launch, 'model_execution', None) is not None:
            self.options['extraArgs']['settings'] = str(Path(base_environment['CLAUDE_CONFIG_DIR']) / 'settings.json')
        if resume is not None:
            self.options["resume"] = resume
        elif session_id is not None:
            self.options["sessionId"] = session_id
        if worker_channel is not None:
            # Speak to the daemon as this worker's own canonical actor.  Two
            # mechanisms keep a settings-file MCP server from replacing that
            # identity: strictMcpConfig makes the CLI use ONLY the servers we
            # inject via mcp_servers, while the setting sources control ordinary
            # Claude configuration independently.  P2 may load the redirected
            # agent-owned user slot plus project/local slots only after P22 has
            # supplied CLAUDE_CONFIG_DIR in a complete child environment.
            # Legacy launches retain the historical project-only behavior.
            self.options["settingSources"] = (
                ["user", "project", "local"]
                if runtime_context is not None
                else ["project"]
            )
            self.options["strictMcpConfig"] = True
            self.options["mcpServers"] = {"mobe": worker_channel.mcp_server}
            authority = worker_channel.authority
            if authority is not None:
                self.options.update(authority.launch_options)
                self.options["authorityVersion"] = authority.version
            else:
                self.options["allowedTools"] = list(worker_channel.allowed_tools)
                # The CLI allow rule overlaps the state-changing commands it
                # must not reach; Claude Code evaluates deny before allow, so
                # the deny list travels with the allow list in the same bundle.
                if worker_channel.disallowed_tools:
                    self.options["disallowedTools"] = list(
                        worker_channel.disallowed_tools
                    )
        identity_environment = (
            worker_channel.identity_environment() if worker_channel is not None else {}
        )
        runtime_mode_environment = (
            {_RUNTIME_CONTEXT_MODE_ENV: _P2_RUNTIME_CONTEXT_MODE}
            if runtime_context is not None
            else {}
        )
        self._env = {
            **base_environment,
            **provider_environment,
            # Same daemon-bound identity the pi carrier gets (PAC fenced writes
            # and any shell-out to `mobe` need it in the worker's own env);
            # explicit whitelist items, see WorkerChannel.identity_environment.
            **identity_environment,
            **runtime_mode_environment,
            "MOBE_AGENT_SDK_OPTIONS": json.dumps(
                self.options,
                separators=(",", ":"),
            ),
        }
        self._startup_timeout_seconds = startup_timeout_seconds
        self.downloads_sdk = False
        self._logger = logger
        self.last_ready: dict[str, object] | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._cache_check: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._exit_task: asyncio.Task[None] | None = None
        self._stderr_tail = bytearray()
        self._expected_stop = False
        self._exit_logged = False

    @property
    def running(self) -> bool:
        process = self._process
        return process is not None and process.returncode is None

    @property
    def pid(self) -> int | None:
        process = self._process or self._cache_check
        if process is None or process.returncode is not None:
            return None
        return process.pid

    @property
    def exit_error(self) -> str | None:
        process = self._process
        if process is None or process.returncode is None:
            return None
        detail = summarize_stderr(bytes(self._stderr_tail))
        return f"Agent SDK worker exited with status {process.returncode}" + (
            f": {detail}" if detail else ""
        )

    def missing_sdk(self) -> str | None:
        """What to tell the user if this start is confirmed to lack the SDK; ask after it was stopped."""
        if not self.downloads_sdk or not sdk_is_missing(self.command, self._env):
            return None
        return sdk_not_downloaded_text(self.command, windows=self._job_owned)

    async def _spawn(
        self, command: tuple[str, ...], **options: Any
    ) -> asyncio.subprocess.Process:
        if self._job_owned:
            return await self._process_group.spawn(command, **options)
        return await asyncio.create_subprocess_exec(
            *command, **spawn_kwargs(), **options
        )

    def _cache_check_started(self, process: asyncio.subprocess.Process) -> None:
        self._cache_check = process
        if self._on_created is not None:
            self._on_created()

    async def __aenter__(self) -> Self:
        self.command = await choose_sdk_cache(
            self.command,
            spawn=self._spawn,
            started=self._cache_check_started,
            group=self._process_group,
            env=self._env,
            logger=self._logger,
        )
        self.downloads_sdk = "--cache-dir" in self.command and "--offline" not in self.command
        try:
            return await self._start_worker()
        except ConnectionError as refusal:
            missing = self.options.get("resume")
            if (
                missing is None
                or self._on_missing_session is None
                or is_user_named_session(missing)
                or not claude_answered_missing(self._stderr_tail, missing)
                or not transcript_is_absent(self._env, missing)
            ):
                raise
            await settled(self._process_group)
            try:
                option, session_id = self._on_missing_session(self._env, missing)
            except (OSError, ValueError) as error:
                raise refusal from error
        del self.options["resume"]
        self.options[option] = session_id
        self._env["MOBE_AGENT_SDK_OPTIONS"] = json.dumps(self.options, separators=(",", ":"))
        self._stderr_tail.clear()
        return await self._start_worker()

    async def _start_worker(self) -> Self:
        options = dict(
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=self._env,
        )
        custody = (
            nullcontext()
            if self._runtime_context is None or self._runtime_launch_custody is None
            else self._runtime_launch_custody(self._runtime_context)
        )
        with custody:
            self._process = await observe_readiness(
                self._spawn(self.command, **options),
                logger=self._logger,
                stage="worker-spawn",
            )
            if self._process_group is not None and (
                self._job_owned or self._process.returncode is None
            ):
                self._process_group.register(self._process.pid)
            try:
                if self._on_created is not None:
                    self._on_created()
            except BaseException as error:
                try:
                    await self._close_process()
                except BaseException as stop_error:
                    original = error.error if isinstance(error, _SdkCreationObserverError) else error
                    original.add_note(f"Could not stop the SDK worker after observation failed: {stop_error}")
                raise
        self._expected_stop = False
        self._exit_logged = False
        if self._logger is not None:
            self._logger.info("worker.started", pid=self._process.pid)
        if self._complete_launch is not None and self._logger is not None:
            self._logger.info(
                "worker.environment.receipt",
                actor=self._complete_launch.actor,
                grants=[
                    {"grantId": grant_id, "revision": revision}
                    for grant_id, revision in self._complete_launch.grants
                ],
            )
        assert self._process.stderr is not None
        self._stderr_task = asyncio.create_task(self._drain_stderr())
        self._exit_task = asyncio.create_task(self._watch_process_exit())
        try:
            ready = await observe_readiness(
                self._read_message(timeout=self._startup_timeout_seconds),
                logger=self._logger, stage="sdk-ready",
            )
            if ready.get("type") != "ready":
                raise ConnectionError(f"Agent SDK worker failed to start: {ready!r}")
            self.last_ready = dict(ready)
            session_id = ready.get("sessionId")
            expected_ref = self.options.get("resume") or self.options.get("sessionId")
            if expected_ref is not None and session_id != expected_ref:
                raise ConnectionError(
                    f"Claude session {expected_ref!r} was not established: "
                    f"worker reported {session_id!r}"
                )
            if (
                isinstance(session_id, str)
                and session_id
                and self._on_session_established is not None
            ):
                self._on_session_established(session_id)
            if self._logger is not None:
                self._logger.info(
                    "worker.ready",
                    pid=self._process.pid,
                    last_session_id=self._last_session_id,
                    **{"spec.session_ref": self.spec.session_ref},
                    session_decision="resume" if "resume" in self.options else "fresh-mint",
                    sessionId=session_id,
                )
            return self
        except BaseException as error:
            if isinstance(error, TimeoutError) and self._logger is not None:
                # Distinct from worker.exited: the process is ALIVE but never
                # emitted ready (a hung connect, e.g. bad harness args leaving
                # the CLI on stdin, or a throttled handshake). Without this
                # event the restart loop is silent about why.
                self._logger.log(
                    "error",
                    "worker.startup_timeout",
                    pid=self._process.pid,
                    timeoutSeconds=self._startup_timeout_seconds,
                    stderrTail=startup_stderr_tail(bytes(self._stderr_tail)),
                )
            await self._close_process()
            resume_ref = self.options.get("resume")
            if resume_ref is not None and isinstance(error, Exception):
                raise ConnectionError(
                    f"Claude resume target {resume_ref!r} failed: {error}"
                ) from error
            raise

    async def __aexit__(self, *args: object) -> bool:
        self._expected_stop = True
        await self._close_process()
        return False

    async def _close_process(self) -> None:
        process = self._process
        if process is None:
            return
        kill_signal = getattr(signal, "SIGKILL", signal.SIGTERM)
        if process.returncode is None:
            try:
                await self._write_message({"op": "stop"})
                await asyncio.wait_for(process.wait(), timeout=2.0)
            except (ConnectionError, TimeoutError):
                if (
                    self._process_group is not None
                    and self._process_group.exists(process.pid)
                ):
                    self._process_group.signal(process.pid, signal.SIGTERM)
                else:
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=1.0)
                except TimeoutError:
                    if (
                        self._process_group is not None
                        and self._process_group.exists(process.pid)
                    ):
                        self._process_group.signal(process.pid, kill_signal)
                    process.kill()
                    await process.wait()
        if self._process_group is not None and self._process_group.exists(process.pid):
            self._process_group.signal(process.pid, kill_signal)
        if self._stderr_task is not None:
            await self._stderr_task
        if self._exit_task is not None:
            await self._exit_task
        self._write_exit_log(process, process.returncode)
        if self._process_group is not None:
            self._process_group.release_if_gone(process.pid)
        self._process = None
        self._stderr_task = None
        self._exit_task = None

    async def query(self, prompt: str) -> None:
        await self._write_message({"op": "query", "prompt": prompt})

    async def receive_response(self) -> AsyncIterator[object]:
        while True:
            message = await self._read_message()
            message_type = message.get("type")
            if message_type == "progress":
                phase = message.get("phase")
                summary = message.get("summary")
                if not isinstance(phase, str) or not isinstance(summary, str):
                    # Progress is advisory; a malformed side-channel frame from
                    # the worker must not fail the authoritative turn result.
                    continue
                detail = message.get("detail")
                tool_call_id = message.get("toolCallId")
                tool_name = message.get("toolName")
                yield ProgressObservation(
                    phase=phase,
                    summary=summary,
                    tool_call_id=tool_call_id
                    if isinstance(tool_call_id, str)
                    else None,
                    tool_name=tool_name if isinstance(tool_name, str) else None,
                    detail=detail if isinstance(detail, dict) else None,
                    terminal=message.get("terminal") is True,
                )
                continue
            if message_type != "result":
                raise ConnectionError(
                    f"unexpected Agent SDK worker message: {message!r}"
                )
            output = message.get("result", "")
            if not isinstance(output, str):
                output = str(output)
            yield _WireResult(output, is_error=message.get("isError") is True)
            return

    async def interrupt(self) -> None:
        await self._write_message({"op": "interrupt"})

    async def steer(self, message: str, *, timeout: float | None = None) -> str:
        """Claude has no non-destructive same-turn steer; advance the turn.

        The Agent SDK exposes only ``interrupt`` on a live turn, so the
        honest mechanism for the timeout path is to end the running turn and
        let the QUEUED delivery start next.  The message argument is ignored
        on purpose and never injected: Claude's own next turn delivers it, so
        the runtime keeps it queued (disposition ``advanced``, not consumed).
        """

        del message, timeout
        await self.interrupt()
        return "advanced"

    async def _write_message(self, message: dict[str, object]) -> None:
        process = self._process
        if process is None or process.stdin is None or process.returncode is not None:
            raise ConnectionError("Agent SDK worker is not running")
        process.stdin.write(
            json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n"
        )
        try:
            await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as error:
            raise ConnectionError("Agent SDK worker input closed") from error

    async def _read_message(self, *, timeout: float | None = None) -> dict[str, object]:
        process = self._process
        if process is None or process.stdout is None:
            raise ConnectionError("Agent SDK worker is not running")
        read = process.stdout.readline()
        line = await read if timeout is None else await asyncio.wait_for(read, timeout)
        if not line:
            detail = self._stderr_tail.decode("utf-8", errors="replace")[-4096:]
            raise ConnectionError(
                "Agent SDK worker exited before replying"
                + (f": {detail}" if detail else "")
            )
        try:
            value = json.loads(line)
        except json.JSONDecodeError as error:
            raise ConnectionError("Agent SDK worker emitted invalid JSON") from error
        if not isinstance(value, dict):
            raise ConnectionError("Agent SDK worker message must be an object")
        return value

    async def _drain_stderr(self) -> None:
        assert self._process is not None and self._process.stderr is not None
        while chunk := await self._process.stderr.read(4096):
            self._stderr_tail.extend(chunk)
            if len(self._stderr_tail) > 16 * 1024:
                del self._stderr_tail[: len(self._stderr_tail) - 16 * 1024]

    async def _watch_process_exit(self) -> None:
        process = self._process
        if process is None:
            return
        returncode = await process.wait()
        if self._stderr_task is not None:
            await self._stderr_task
        if self._logger is not None:
            self._write_exit_log(process, returncode)

    def _write_exit_log(
        self, process: asyncio.subprocess.Process, returncode: int | None
    ) -> None:
        if self._logger is None or self._exit_logged or returncode is None:
            return
        self._exit_logged = True
        event = "worker.stopped" if self._expected_stop else "worker.exited"
        self._logger.log(
            "info" if self._expected_stop else "error",
            event,
            pid=process.pid,
            returnCode=returncode,
            stderrTail=(
                summarize_stderr(bytes(self._stderr_tail))
                if self._expected_stop
                else startup_stderr_tail(bytes(self._stderr_tail))
            ),
        )


def create_claude_sdk_client(
    spec: HarnessLaunchSpec,
    *,
    env: Mapping[str, str] | None = None,
    worker_channel: WorkerChannel | None = None,
    session_id: str | None = None,
    resume: str | None = None,
    last_session_id: str | None = None,
    on_session_established: Callable[[str], None] | None = None,
    on_created: Callable[[], None] | None = None,
    on_missing_session: Callable[[Mapping[str, str], str], tuple[str, str]] | None = None,
    process_group: OwnedProcessGroup | None = None,
    complete_launch: "ChildEnvironmentLaunch | None" = None,
    runtime_launch_custody: (
        Callable[[AgentRuntimeContext], AbstractContextManager[None]] | None
    ) = None,
) -> AgentSdkClient:
    logger = (
        Logger.worker(worker_channel.state_dir, runtime="claude", name=spec.name)
        if worker_channel is not None
        else None
    )
    return IsolatedAgentSdkClient(
        spec,
        env=env,
        worker_channel=worker_channel,
        logger=logger,
        session_id=session_id,
        resume=resume,
        last_session_id=last_session_id,
        on_session_established=on_session_established,
        on_created=on_created,
        on_missing_session=on_missing_session,
        process_group=process_group,
        complete_launch=complete_launch,
        runtime_launch_custody=runtime_launch_custody,
    )


class ClaudeAgentSdkProcess(StreamingTurnProcess):
    """Serialize daemon deliveries through one persistent SDK conversation."""

    def __init__(
        self,
        spec: HarnessLaunchSpec,
        *,
        client_factory: ClientFactory | None = None,
        env: Mapping[str, str] | None = None,
        worker_channel: WorkerChannel | None = None,
        complete_launch: "ChildEnvironmentLaunch | None" = None,
        reconnect_delay_seconds: float = 0.25,
        on_turn_failure_for_spec: TurnFailureSpecObserver | None = None,
        on_turn_completed: TurnCompletedObserver | None = None,
        last_session_id: str | None = None,
        runtime_launch_custody: (
            Callable[[AgentRuntimeContext], AbstractContextManager[None]] | None
        ) = None,
        actor_host: ActorHost | None = None,
        actor_host_fallback: Callable[[], object] | None = None,
        on_created: Callable[[Any], None] | None = None,
    ) -> None:
        if spec.harness != "claude" or not spec.headless:
            raise ValueError("Claude Agent SDK requires a managed headless spec")
        self.spec = spec
        self._session_id = spec.session_ref or str(uuid4())
        self._established = spec.session_ref is not None
        self._last_session_id = last_session_id
        self.replaced_session: str | None = None
        self._opening: tuple[str, str] | None = None
        self._replacement_pending = False
        self._env = env
        self._complete_launch = complete_launch
        self._runtime_launch_custody = runtime_launch_custody
        self._on_created = on_created
        self.sdk_client: IsolatedAgentSdkClient | None = None
        _validated_claude_launch_environment(
            spec,
            env=env,
            worker_channel=worker_channel,
            complete_launch=complete_launch,
        )
        # One stable worker identity across client reconnects: every reconnected
        # SDK client re-injects the same canonical actor and session ref.
        self.worker_channel = worker_channel
        # Shared OS custody of the current client's worker group.  A graceful
        # stop can time out when the worker is still resolving its ``uv``
        # environment; force_stop then drains the group by PID so the lifecycle
        # effect settles instead of leaving the wrapper alive-but-unstoppable.
        self._process_group = _sdk_process_group()
        logger = (
            Logger.worker(worker_channel.state_dir, runtime="claude", name=spec.name)
            if worker_channel is not None
            else None
        )
        super().__init__(
            harness="claude",
            label="Claude Agent SDK",
            client_factory=client_factory or self._build_client,
            thread_name=f"mobe-claude-sdk-{spec.name}",
            logger=logger,
            reconnect_delay_seconds=reconnect_delay_seconds,
            force_stop=self._process_group.force_close,
            force_stopped=self._process_group.stopped,
            force_stop_join_seconds=PROCESS_FORCE_JOIN_SECONDS,
            liveness_probe=self._process_group.liveness,
            on_turn_failure=(
                (
                    lambda failure: on_turn_failure_for_spec(
                        failure,
                        harness="claude",
                        provider=spec.model_provider,
                        model=spec.model,
                        worker=spec.name,
                        runtime_context=(
                            None
                            if worker_channel is None
                            else worker_channel.runtime_context
                        ),
                    )
                )
                if on_turn_failure_for_spec is not None
                else None
            ),
            on_turn_completed=on_turn_completed,
            actor_host=actor_host,
            actor_host_fallback=actor_host_fallback,
        )

    @property
    def session_ref(self) -> str:
        """The session id the current (or next) client resumes or establishes."""
        return self._session_id

    @property
    def last_ready(self) -> Mapping[str, object] | None:
        """The raw ready frame of the current client, including authority."""
        with self._lock:
            client = self._client
        ready = getattr(client, "last_ready", None)
        return dict(ready) if isinstance(ready, Mapping) else None

    def _session_established(self, session_id: str) -> None:
        self._session_id = session_id
        self._established = True
        self._replacement_pending = False
        if self._opening is not None and self._opening[0] == session_id:
            self.replaced_session = self._opening[1]

    @property
    def creation_observer_error(self) -> BaseException | None:
        error = self.last_failure
        return error.error if isinstance(error, _SdkCreationObserverError) else None

    def _observe_worker_creation(self) -> None:
        if self._on_created is not None:
            try:
                self._on_created(self)
            except BaseException as error:
                raise _SdkCreationObserverError(error) from error

    def _replace_missing_session(self, environment: Mapping[str, str], missing: str) -> tuple[str, str]:
        context = None if self.worker_channel is None else self.worker_channel.runtime_context
        if context is not None:
            directory = Path(context.roots.session_root).parent.parent
        elif self.worker_channel is not None:
            directory = self.worker_channel.state_dir / "agents" / self.spec.name
        else:
            raise OSError("no state directory to keep the replaced session id")
        try:
            option, session_id = replace_session(directory, environment, missing=missing, cwd=self.spec.cwd)
        except (OSError, ValueError) as error:
            if self._logger is not None:
                self._logger.error("worker.session.record_failed", missingSessionId=missing, recordFile=str(directory / RECORD_NAME), errorType=type(error).__name__)
            raise
        if option == "sessionId":
            self._opening = (session_id, missing)
        self._replacement_pending = True
        if self._logger is not None:
            self._logger.warn("worker.session.replaced", missingSessionId=missing, sessionId=session_id, decision=option)
        return option, session_id

    def _build_client(self) -> AgentSdkClient:
        self.sdk_client = create_claude_sdk_client(
            self.spec,
            env=self._env,
            worker_channel=self.worker_channel,
            session_id=None if self._established else self._session_id,
            resume=self._session_id if self._established else None,
            last_session_id=self._last_session_id,
            on_session_established=self._session_established,
            on_created=self._observe_worker_creation if self._on_created is not None else None,
            on_missing_session=None if self._replacement_pending else self._replace_missing_session,
            process_group=self._process_group,
            complete_launch=self._complete_launch,
            runtime_launch_custody=self._runtime_launch_custody,
        )
        return self.sdk_client
