# Decision record (S9 layer D, 2026-12-08):
# - The CLI front launcher for interactive codex (`_start_interactive_codex`,
#   its foreground attach root and resume TUI argument stripping) is deleted;
#   the daemon starts codex members in daemon-managed terminals through
#   `agent.start`. The codex argument and plugin checks that
#   `mobe agent start` runs before it sends that request stay here.
"""Interactive pi session launches and codex argument checks."""

from __future__ import annotations

from mobe.cli.commands.common.services import get_services
from typing import Any
from mobe.kernel import child_state_environment
from pathlib import Path
from mobe.error import codes
import os
import subprocess
import sys
import time

from mobe.cli.commands.agent.runtime.interactive import _announce_plugin_skips, _handover_prompt, _interactive_actor, _interactive_cli_identity, _plugin_skip_warnings, _publish_session_ref, _runtime_launch_custody, _terminate_process, _wait_foreground, _with_plugin_warnings
from mobe.cli.commands.common.support import JsonObject
_PI_SESSION_IDENTITY_FLAGS = frozenset(
    {
        "--session-id",
        "--session",
        "--fork",
        "--continue",
        "-c",
        "--resume",
        "-r",
        "--mode",
        "--print",
        "-p",
        "--no-session",
    }
)


def _reject_pi_session_identity_args(runtime_args: tuple[str, ...]) -> None:
    services = get_services()
    for arg in runtime_args:
        flag = arg.split("=", 1)[0]
        if flag in _PI_SESSION_IDENTITY_FLAGS:
            raise services.CliError(
                codes.INVALID_ARGUMENT,
                f"{flag} changes pi session identity or mode, which mobe owns "
                "on an attached launch",
            )


def _registration_clock() -> float:
    """Monotonic clock for the interactive attach-registration waits.

    A seam local to these waits: tests patch it here instead of the global
    ``time.monotonic``, which every thread in the process shares (a leaked
    background thread once consumed a test's first tick and the wait never
    ended, hanging a CI shard for 30 minutes).
    """

    return time.monotonic()


def _interactive_pi_plugin_plan():
    from mobe.core.app.plugins import PluginManifestError, load_manifest, pi_plan

    services = get_services()
    try:
        return pi_plan(load_manifest(services._mobe_home()))
    except PluginManifestError as error:
        raise services.CliError(codes.INVALID_ARGUMENT, str(error)) from error
    except FileNotFoundError as error:
        raise services.CliError(codes.HARNESS_START_FAILED, str(error)) from error


def _start_interactive_pi(
    *,
    name: str,
    nickname: str | None,
    cwd: Path,
    resume: str | None,
    runtime_args: tuple[str, ...],
    model_provider: str | None,
    model: str | None,
    json_output: bool,
) -> JsonObject:
    """Launch a real pi TUI with the mobe attach carrier extension loaded.

    Same five phases as the Claude interactive launcher (design
    docs/notes/design-tui-launcher.md): prepare (validate + agent.create +
    identity), spawn_tui (foreground, terminal inherited), attach_and_register
    (poll ps until the carrier's session.register lands), wait_foreground,
    teardown (terminate stragglers; the carrier's own session_shutdown
    unregister is the normal exit path and the daemon TTL reclaims anything
    else).
    """
    services = get_services()

    from mobe.kernel import HarnessLaunchSpec
    from mobe.daemon import pi_model_args
    from mobe.kernel import agent_uri_actor
    from mobe.daemon import PI_HARNESS_ATTACH_EXTENSION
    from mobe.daemon import pi_session_id
    from mobe.daemon import SessionFileError, resolve_legacy_pi_resume_session

    _reject_pi_session_identity_args(runtime_args)
    plugin_plan = _interactive_pi_plugin_plan()

    provider_spec = HarnessLaunchSpec(
        "pi",
        name,
        False,
        args=runtime_args,
        cwd=str(cwd),
        model_provider=model_provider,
        model=model,
    )
    selected_args = pi_model_args(provider_spec)
    if resume is None:
        handover = _handover_prompt(
            services._create_agent_for_start(
                name=name,
                harness="pi",
                runtime="interactive",
                cwd=cwd,
                provider=model_provider,
                model=model,
            )
        )
    else:
        preflight = services.runtime.request(
            "agent.start.preflight",
            {"name": name, "harness": "pi", "runtime": "interactive"},
        )
        if type(preflight.get("resumeCommitGuardVersion")) is not int or int(
            preflight["resumeCommitGuardVersion"]
        ) < 1:
            raise services.CliError(
                "PI_RESUME_GUARD_UNSUPPORTED",
                "daemon does not confirm atomic interactive Pi resume support",
            )
        handover = None
    runtime_projection = services._runtime_context_environment(
        name=name,
        harness="pi",
        cwd=cwd,
        json_output=json_output,
        include_projection=True,
    )
    runtime_environment = (
        None
        if runtime_projection is None
        else {
            key: value
            for key, value in runtime_projection["environment"].items()
            if isinstance(key, str) and isinstance(value, str)
        }
    )
    status = services.runtime.request("ps")
    actor = _interactive_actor(name, status)
    display_name = nickname or agent_uri_actor(actor) or actor
    # Single identity decision: the Harness ref and the pi session id are
    # the same value, translated once at pi's --session-id charset boundary
    # (#192; the raw ref remains the daemon identity key).
    session_ref = resume or str(services.uuid4())
    state_dir = services._state_dir()
    append_system_prompt = (
        "Harness Network is connected through the mobe pi mobe "
        "extension. Harness messages arrive as user messages prefixed "
        "with [Harness Network ...]; each carries only a summary; read a body with harness_read_body, "
        "and answer each with harness_reply or harness_ack — nothing is sent on your behalf. "
        "Use the harness_send/harness_read/harness_progress/harness_reply/harness_ack/"
        "harness_targets/harness_whoami tools for proactive Harness "
        "Network access." + (f"\n\n{handover}" if handover else "")
        # A9: a harness swap starts the conversation from zero. Say so up
        # front, before the first turn.
    )
    legacy_resume_path: Path | None = None
    if resume is not None and runtime_projection is None:
        agent_dir = Path(
            os.environ.get("PI_CODING_AGENT_DIR", str(Path.home() / ".pi" / "agent"))
        ).expanduser()
        try:
            legacy_resume_path = resolve_legacy_pi_resume_session(
                agent_dir, str(cwd), session_ref
            )
        except SessionFileError as error:
            reason = getattr(error, "reason", "unusable")
            code = {
                "not-found": "PI_RESUME_SESSION_UNKNOWN",
                "ambiguous": "PI_RESUME_SESSION_AMBIGUOUS",
                "outside-cwd": "PI_RESUME_SESSION_OUTSIDE_CWD",
            }.get(reason, "PI_RESUME_SESSION_UNRESOLVABLE")
            guidance = (
                "; use controlled-loader (P2) mode for SDK-owned exact lookup"
                if reason == "unusable"
                else ""
            )
            raise services.CliError(code, f"{error}{guidance}") from error
    native_session_args = (
        ("--session", str(legacy_resume_path))
        if legacy_resume_path is not None
        else (
            ("--session", session_ref)
            if resume is not None
            else ("--session-id", pi_session_id(session_ref))
        )
    )
    argv = [
        os.environ.get("HARNESS_PI_BIN", "pi"),
        *selected_args,
        *runtime_args,
        *native_session_args,
        "--name",
        display_name,
        "--extension",
        str(PI_HARNESS_ATTACH_EXTENSION),
        "--append-system-prompt",
        append_system_prompt,
    ]
    plugin_warnings = _plugin_skip_warnings(plugin_plan.skipped)
    _announce_plugin_skips(plugin_warnings)
    # MOBE_HOME-declared payloads ride pi's native session-scoped flags, so a
    # session never depends on launch-directory-local discovery.
    if runtime_projection is None:
        for skill_dir in plugin_plan.skill_dirs:
            argv.extend(["--skill", str(skill_dir)])
        for extension in plugin_plan.extensions:
            argv.extend(["--extension", str(extension)])
    from mobe.identity import apply_runtime_environment_profile

    session_ref_file = state_dir / f"interactive-binding-{services.uuid4().hex}.ref"
    _publish_session_ref(session_ref_file, session_ref)
    process: subprocess.Popen[Any] | None = None
    with _runtime_launch_custody(runtime_projection) as secret_environment:
        environment = apply_runtime_environment_profile(
            os.environ,
            runtime_environment,
            secret_environment,
            {
                # The carrier's canonical identity is child-only and pinned
                # to this daemon's socket (never an ambient production daemon).
                **_interactive_cli_identity(actor, session_ref_file),
                **(
                    {"MOBE_RESUME_GUARDED": "1"}
                    if resume is not None
                    else {}
                ),
                **child_state_environment(services._mobe_home(), state_dir),
            },
        )
        from mobe.daemon import pi_provider_environment

        environment = {
            **environment,
            **pi_provider_environment(
                provider_spec,
                environment,
                native_root=(
                    None
                    if runtime_projection is None
                    else Path(str(runtime_projection["nativeRoot"]))
                ),
                settings_root=(
                    None
                    if runtime_projection is None
                    else Path(str(runtime_projection["projectionRoot"]))
                ),
                allow_legacy_home_fallback=runtime_projection is None,
            ),
        }
        if runtime_projection is not None:
            from mobe.daemon import (
                find_pi_package_root,
                pi_sdk_launch_from_public_projection,
                resolve_approved_pi_project,
            )

            pi_command = (os.environ.get("HARNESS_PI_BIN", "pi"),)
            try:
                trust = resolve_approved_pi_project(
                    cwd=str(cwd),
                    runtime_args=runtime_args,
                    command_name=name,
                    command_headless=False,
                    command_model_provider=model_provider,
                    command_model=model,
                    command_session_ref=resume,
                    command_json_output=json_output,
                )
                sdk_launch = pi_sdk_launch_from_public_projection(
                    runtime_projection,
                    trust=trust,
                    mode="tui",
                    session_id=pi_session_id(session_ref),
                    require_existing_session=resume is not None,
                    pi_package_root=find_pi_package_root(pi_command, environment),
                    model_provider=model_provider,
                    model=model,
                    model_environment=environment,
                    additional_extension_paths=(
                        PI_HARNESS_ATTACH_EXTENSION,
                        *plugin_plan.extensions,
                    ),
                    additional_skill_paths=plugin_plan.skill_dirs,
                    append_system_prompt=(append_system_prompt,),
                    session_name=display_name,
                )
            except ValueError as error:
                raise services.CliError(
                    codes.INVALID_ARGUMENT, str(error)
                ) from error
            argv = list(sdk_launch.argv)
        process = subprocess.Popen(
            argv,
            cwd=cwd,
            env=environment,
            stdout=sys.stderr if json_output else None,
        )
    try:
        registered = False
        # An attended launch may stall on pi's project-trust prompt before
        # the extension ever runs: the deadline is generous, and the error
        # names that exact cause (research finding E8).
        deadline = _registration_clock() + 180.0
        while _registration_clock() < deadline:
            status = services.runtime.request("ps")
            sessions = status.get("interactiveSessions", [])
            registered = isinstance(sessions, list) and any(
                isinstance(item, dict)
                and item.get("actor") == actor
                and item.get("sessionRef") == session_ref
                and item.get("source") == "pi-extension"
                for item in sessions
            )
            if registered or process.poll() is not None:
                break
            services.time.sleep(0.1)
        if not registered:
            exited = process.poll() is not None
            if not exited:
                _terminate_process(process)
            else:
                process.wait()
            if resume is not None and exited:
                raise services.CliError(
                    "PI_RESUME_SESSION_UNKNOWN",
                    f"Pi did not find exact session {session_ref!r}; no fresh "
                    "session was created",
                )
            raise services.CliError(
                "PI_RESUME_TUI_ATTACH_FAILED"
                if resume is not None
                else "CHANNEL_REGISTRATION_FAILED",
                f"pi exited or timed out before attach registration for {actor}; "
                "if the project-trust prompt was showing, trust the project "
                "and retry",
            )
        returncode = _wait_foreground(process)
    finally:
        if process is not None and process.poll() is None:
            _terminate_process(process)
        session_ref_file.unlink(missing_ok=True)
    return _with_plugin_warnings(
        {
            "ok": returncode == 0,
            "actor": actor,
            "provider": "pi",
            "runtime": "interactive",
            "sessionRef": session_ref,
            "runtimeExitCode": returncode,
        },
        plugin_warnings,
    )


def _interactive_codex_runtime_args(runtime_args: tuple[str, ...]) -> tuple[str, ...]:
    from mobe.kernel import interactive_codex_runtime_args

    try:
        return interactive_codex_runtime_args(runtime_args)
    except ValueError as error:
        raise get_services().CliError(codes.INVALID_ARGUMENT, str(error)) from error


def _interactive_codex_plugin_plan(*, member_terminal: bool = False):
    from mobe.core.app.plugins import codex_plan, load_manifest
    from mobe.kernel import validate_codex_member_plugins

    services = get_services()
    try:
        plan = codex_plan(load_manifest(services._mobe_home()))
        if member_terminal:
            validate_codex_member_plugins(plan.config_args)
        return plan
    except ValueError as error:
        raise services.CliError(codes.INVALID_ARGUMENT, str(error)) from error
