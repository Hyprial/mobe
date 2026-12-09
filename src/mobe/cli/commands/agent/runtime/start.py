"""Launch a member through the daemon or the interactive CLI connector."""

from __future__ import annotations

from mobe.cli.commands.common.services import get_services

from typing import Any
from mobe.kernel import LIFECYCLE_IPC_MARGIN_SECONDS, LIFECYCLE_OPERATION_DEADLINE_SECONDS, LIFECYCLE_WAIT_MARGIN_SECONDS
from pathlib import Path
from mobe.error import codes
import typer

from mobe.cli.output import warn
from mobe.cli.commands.agent.admin import agent_app
from mobe.cli.commands.common.support import JsonObject, _resolved_agent_cwd, _resolved_interactive_resume_cwd


def _old_daemon_ignore_refusal(error: BaseException) -> bool:
    code = getattr(error, "code", None)
    if code == codes.METHOD_NOT_FOUND:
        return True
    if code != codes.INVALID_ARGUMENT:
        return False
    message = str(error).lower()
    return any(
        marker in message
        for marker in (
            "declared schema",
            "additional propert",
            "ignorestoredharnessargs",
            "unknown field",
            "unexpected field",
        )
    )


def _request_start(
    services: Any,
    method: str,
    params: JsonObject,
    *,
    ignore_stored_args: bool,
    timeout: float | None = None,
) -> Any:
    try:
        return services.runtime.request(
            method,
            params,
            **({"timeout": timeout} if timeout is not None else {}),
        )
    except Exception as error:
        if ignore_stored_args and _old_daemon_ignore_refusal(error):
            data = getattr(error, "data", None)
            raise services.CliError(
                str(getattr(error, "code", codes.INVALID_ARGUMENT)),
                "the daemon does not support --ignore-stored-args; "
                "upgrade the daemon and retry",
                data if isinstance(data, dict) else None,
            ) from error
        raise


@agent_app.command(
    "start",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def start(
    ctx: typer.Context,
    harness_kind: str = typer.Argument(..., help="claude, pi, codex, jev, or agy."),
    name: str = typer.Option(..., "--name"),
    nickname: str | None = typer.Option(None, "--nickname"),
    cwd: Path | None = typer.Option(None, "--cwd"),
    headless: bool = typer.Option(False, "--headless"),
    member: str | None = typer.Option(None, "--member", help="Select the harness member to start."),
    resume: str | None = typer.Option(
        None,
        "--resume",
        help=(
            "Resume an existing session by id: interactive claude, pi, and "
            "codex, or headless claude, pi, and codex. Interactive Codex "
            "requires an existing Agent. "
            "jev has no persistent session. "
            "A missing session is refused, never replaced with a fresh one."
        ),
    ),
    model: str | None = typer.Option(None, "--model", help="Logical model for a new agent. To change a binding, use mobe agent model configure."),
    effort: str | None = typer.Option(None, "--effort", help="Reasoning effort: Codex none/minimal/low/medium/high/xhigh/max/ultra; Claude low/medium/high/xhigh/max; Agy low/medium/high. Omitted keeps the model vendor default; model support varies."),
    ignore_stored_args: bool = typer.Option(
        False,
        "--ignore-stored-args",
        help=(
            "One-shot: do not merge stored harnessArgs for this start; "
            "stored values remain unchanged."
        ),
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Start a harness connector through the daemon."""
    services = get_services()

    def operation() -> Any:
        services = get_services()
        nonlocal headless

        from mobe.daemon import ModelProviderError, validate_model_selection

        runtime_args = tuple(ctx.args)
        if any(arg.split("=", 1)[0] == "--replace-interactive" for arg in runtime_args):
            raise services.CliError(codes.INVALID_ARGUMENT, "Unknown option --replace-interactive")
        if any(arg.split("=", 1)[0] in {"--provider", "--tier", "--model"} for arg in runtime_args):
            raise services.CliError(codes.INVALID_ARGUMENT, "use --model on creation or mobe agent model configure")
        if harness_kind not in {"claude", "pi", "codex", "jev", "agy"}:
            raise services.CliError(
                codes.INVALID_ARGUMENT,
                "harness kind must be claude, pi, codex, jev, or agy",
            )
        if harness_kind == "jev":
            if runtime_args:
                raise services.CliError(
                    codes.INVALID_ARGUMENT,
                    "jev does not accept positional runtime arguments after '--'",
                )
            if resume is not None:
                raise services.CliError(
                    codes.INVALID_ARGUMENT,
                    "jev has no persistent session",
                )
            headless = True
        if harness_kind == "claude":
            from mobe.cli.commands.agent.runtime.rules.permission_rules import (
                inert_path_rules,
            )

            rule_cwd = _resolved_agent_cwd(name, cwd)
            findings = inert_path_rules(runtime_args, rule_cwd)
            if findings.refuse:
                raise services.CliError(
                    codes.INVALID_ARGUMENT,
                    "these claude permission rules would be accepted but would "
                    "not do what they say. A path rule for Write, MultiEdit, "
                    "NotebookEdit or Glob never matches (Edit covers the first "
                    "three, Read covers Glob; to match every use of a tool "
                    "regardless of path, write only the tool name); Edit covers "
                    "every file-modifying tool, so a Write-only restriction "
                    "cannot be expressed with a path rule. In a CLI flag a "
                    f"single leading slash anchors at the working directory "
                    f"({rule_cwd}), so an absolute path needs a double slash: "
                    + "; ".join(f"{old} -> {new}" for old, new in findings.refuse),
                )
            for old, new in findings.warn:
                warn(
                    f"{old} anchors at the working directory ({rule_cwd}), not at "
                    f"the filesystem root; if you meant the absolute path, write {new}",
                    json_output=json_output,
                )
        try:
            validate_model_selection(
                harness_kind, None, model,
                context=f"mobe agent start --name {name}",
                effort=effort,
                args=runtime_args,
            )
        except ModelProviderError as error:
            raise services.CliError(codes.INVALID_ARGUMENT, str(error)) from error
        attach_mechanism = None
        if not headless:
            from mobe.daemon import declare
            from mobe.kernel import Capability, SupportLevel

            attach = declare(harness_kind, headless=False).get(Capability.INTERACTIVE_ATTACH)
            if attach is not None and attach.level is SupportLevel.NATIVE:
                attach_mechanism = attach.mechanism
        daemon_interactive = attach_mechanism in {"channel", "extension", "app_server"}
        plugin_warnings = []
        if attach_mechanism == "channel":
            from mobe.cli.commands.agent.runtime.claude import (
                _interactive_claude_plugin_plan,
                _reject_claude_session_identity_args,
            )
            from mobe.cli.commands.agent.runtime.interactive import _interactive_actor_name

            _interactive_actor_name(name)
            _reject_claude_session_identity_args(runtime_args)
            _interactive_claude_plugin_plan()
        elif attach_mechanism in {"extension", "app_server"}:
            from mobe.cli.commands.agent.runtime.interactive import _announce_plugin_skips, _plugin_skip_warnings
            from mobe.cli.commands.agent.runtime import sessions

            if attach_mechanism == "extension":
                sessions._reject_pi_session_identity_args(runtime_args)
                plan = sessions._interactive_pi_plugin_plan()
            else:
                sessions._interactive_codex_runtime_args(runtime_args)
                plan = sessions._interactive_codex_plugin_plan(member_terminal=True)
            plugin_warnings = _plugin_skip_warnings(plan.skipped)
            _announce_plugin_skips(plugin_warnings)
        resolved_cwd = _resolved_agent_cwd(name, cwd)
        if resume is not None:
            if harness_kind not in {"claude", "pi", "codex"}:
                raise services.CliError(
                    codes.INVALID_ARGUMENT,
                    f"interactive {harness_kind} has no resumable native runtime"
                    if not headless
                    else f"headless {harness_kind} has no resumable native runtime",
                )
            if not resume.strip():
                raise services.CliError(
                    codes.INVALID_ARGUMENT, "--resume requires a session id"
                )
            if attach_mechanism == "app_server" and cwd is not None:
                resolved_cwd = _resolved_interactive_resume_cwd(name, cwd)
        if not headless and not daemon_interactive:
            raise services.CliError(
                codes.UNSUPPORTED_CAPABILITY,
                f"{harness_kind} does not support interactive_attach; "
                "use --headless or start an interactive claude session instead",
            )
        params: JsonObject = {
            "name": name,
            "harness": harness_kind,
            "mode": "interactive" if daemon_interactive else "headless",
        }
        if model is not None:
            params["modelConfiguration"] = {"harness": harness_kind, "mode": params["mode"], "model": model}
        for key, value in (("member", member), ("nickname", nickname), ("effort", effort)):
            if value is not None:
                params[key] = value
        if cwd is not None:
            params["cwd"] = str(resolved_cwd)
        if runtime_args:
            params["args"] = list(runtime_args)
        if ignore_stored_args:
            params["ignoreStoredHarnessArgs"] = True
        timeout = 2 * LIFECYCLE_OPERATION_DEADLINE_SECONDS + 3 * LIFECYCLE_WAIT_MARGIN_SECONDS + LIFECYCLE_IPC_MARGIN_SECONDS
        if resume is not None:
            params["sessionRef"] = resume.strip()
        started = _request_start(services, "agent.start", params, ignore_stored_args=ignore_stored_args, timeout=timeout)
        if isinstance(started, dict):
            for warning in started.get("warnings", ()):
                if isinstance(warning, str):
                    warn(warning, json_output=json_output)
        if daemon_interactive:
            from mobe.cli.commands.agent.tui import member_terminal

            if not isinstance(started, dict):
                raise services.CliError(codes.INVALID_RESPONSE, "Invalid agent start receipt.")
            if plugin_warnings:
                from mobe.cli.commands.agent.runtime.interactive import _with_plugin_warnings

                started = _with_plugin_warnings(dict(started), plugin_warnings)
            return member_terminal(name, member, json_output=json_output, started=started)
        return started

    services.runtime.execute(operation, json_output=json_output)
