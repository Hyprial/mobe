"""Launch a member through the daemon, which runs it in a background terminal.

The command names no run mode: there is one. A real terminal enters the member's
screen after the start; `--detach` and `--json` do not. Whether a harness has a
screen at all comes from its declared capability, and whether it can be started is
the daemon's answer. `--headless` and `--replace-interactive` are unknown options;
they are refused here because unknown options otherwise reach the harness, or
fill the optional harness argument, so this is checked before anything else.

Once the daemon has accepted a start, a failure to open the screen is a warning:
whatever it is, the answer must say the Agent has started, or it gets started twice.

Which model provider Claude and agy can use in a terminal is the daemon's rule. It
is not checked here as well: two answers to one mistake did not agree.

The daemon's warnings go to stderr as text, before a terminal opens, and are
then left out of the printed result; with ``--json`` they are only in the
result (#2874).
"""

from __future__ import annotations

from mobe.cli.commands.common.services import get_services

import shlex
from typing import Any
from uuid import uuid4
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


def _saved_model_next_step(services: Any, params: JsonObject, tier: str | None) -> str:
    requested, harness = params["model"], params["harness"]
    target = {"name": params["name"], **({"member": params["member"]} if "member" in params else {})}
    named = ["--member", params["member"]] if "member" in params else []
    use_saved = (
        f"Leave out --tier and name {harness} to use the saved model."
        if tier is not None else "Leave out --model to use the saved model."
    )
    try:
        status = services.runtime.request("agent.model.status", target)
        command = [
            "mobe", "agent", "model", "configure", params["name"],
            "--harness", status["binding"]["configuration"]["harness"], "--model", requested,
            "--binding-revision", str(int(status["binding"]["bindingRevision"])),
            "--cell-revision", str(int(status["cell"]["revision"])),
            "--operation-id", uuid4().hex, *named,
        ]
    except Exception:  # noqa: BLE001 - the refusal must still be shown when the saved state cannot be read
        read = shlex.join(["mobe", "agent", "model", "status", params["name"], *named])
        return (f"{use_saved} To change it, read the two revisions with '{read}', then run "
                f"'mobe agent model configure' with --model {requested}.")
    return f"{use_saved} To change it, run '{shlex.join(command)}', then run this command again."


def _request_start(
    services: Any,
    method: str,
    params: JsonObject,
    *,
    ignore_stored_args: bool,
    timeout: float | None = None,
    tier: str | None = None,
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
        data = getattr(error, "data", None)
        if (getattr(error, "code", None) == codes.MODEL_COMBINATION_UNSUPPORTED and "model" in params
                and isinstance(data, dict) and data.get("reason") == "model-mismatch"):
            raise services.CliError(
                codes.MODEL_COMBINATION_UNSUPPORTED,
                f"{error} {_saved_model_next_step(services, params, tier)}",
                data,
            ) from error
        raise


@agent_app.command(
    "start",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def start(
    ctx: typer.Context,
    harness_kind: str | None = typer.Argument(None, help="claude, pi, codex, jev, or agy; optional with --tier."),
    name: str = typer.Option(..., "--name"),
    tier: str | None = typer.Option(None, "--tier", help="Select fast, strong, or super; it chooses harness/provider/model, so it cannot be combined with any of them."),
    nickname: str | None = typer.Option(None, "--nickname"),
    cwd: Path | None = typer.Option(None, "--cwd"),
    detach: bool = typer.Option(False, "--detach", help="Start without entering the screen."),
    member: str | None = typer.Option(None, "--member", help="Select the harness member to start."),
    resume: str | None = typer.Option(
        None,
        "--resume",
        help=(
            "Resume an existing session by id: claude, pi, and codex. Codex "
            "requires an existing Agent. "
            "jev has no persistent session. "
            "A missing session is refused, never replaced with a fresh one."
        ),
    ),
    model_provider: str | None = typer.Option(
        None,
        "--provider",
        help="Model vendor (for example deepseek); separate from the harness kind.",
    ),
    model: str | None = typer.Option(None, "--model", help="Model id."),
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
        nonlocal harness_kind, model_provider, model

        from mobe.daemon import ModelProviderError, validate_model_selection

        from mobe.kernel import TIERS

        runtime_args = tuple(ctx.args)
        given_args = (harness_kind or "", *runtime_args)
        gone = {arg.split("=", 1)[0] for arg in given_args} & {"--replace-interactive", "--headless"}
        if gone:
            raise services.CliError(
                codes.INVALID_ARGUMENT,
                f"Unknown option {min(gone)}: every Agent runs in a background terminal. "
                "Run the command again without it; add --detach to stay out of the screen.",
            )
        if tier is not None and tier not in TIERS:
            raise services.CliError(codes.INVALID_ARGUMENT, "tier must be fast, strong, or super")
        explicit_selection = (
            harness_kind is not None or model_provider is not None or model is not None
            or any(arg in {"--provider", "--model"} or arg.startswith(("--provider=", "--model="))
                   for arg in runtime_args)
        )
        if tier is not None and explicit_selection:
            # --tier CHOOSES harness/provider/model.  Combined with an explicit
            # one it used to be dropped without a word, starting e.g. a pi with
            # no model vendor or model, silently running the harness's global default
            # (2026-09-21: `start pi --tier super` -> kimi-coding/k3 -> 403).
            # Refuse here, before any daemon call: no agent, no desired state.
            given = [
                label
                for label, present in (
                    (f"harness {harness_kind!r}", harness_kind is not None),
                    ("--provider", model_provider is not None),
                    ("--model", model is not None),
                    (
                        "--provider/--model after '--'",
                        any(
                            arg in {"--provider", "--model"}
                            or arg.startswith(("--provider=", "--model="))
                            for arg in runtime_args
                        ),
                    ),
                )
                if present
            ]
            raise services.CliError(
                codes.INVALID_ARGUMENT,
                f"--tier {tier} chooses harness/provider/model itself; it "
                f"cannot be combined with {', '.join(given)}. Use either "
                f"`mobe agent start --tier {tier} --name ...` or an explicit harness "
                "with --provider/--model",
            )
        if tier is not None and not explicit_selection:
            # Resolve inside the daemon so the audit uses its own runtime
            # profile, not caller-supplied evidence.  Selection is static
            # configuration, so this is one ordinary IPC round-trip: the
            # request no longer waits on any liveness probe (2026-09-21).
            # Availability recorded by `agent tiers probe` never enters this path.
            # No per-candidate probe budget is passed: the request port applies
            # its single ordinary round-trip default.
            resolved = services.runtime.request(
                "dispatch.matrix.resolve", {"tier": tier, "name": name},
            )
            choice = resolved["selected"]
            harness_kind, model_provider, model = choice["harness"], choice["provider"], choice["model"]
        if harness_kind not in {"claude", "pi", "codex", "jev", "agy"}:
            raise services.CliError(
                codes.INVALID_ARGUMENT,
                "harness kind must be claude, pi, codex, jev, or agy (or use --tier without explicit model selection)",
            )
        if harness_kind == "jev":
            if runtime_args:
                raise services.CliError(
                    codes.INVALID_ARGUMENT,
                    "jev does not accept positional runtime arguments after '--'",
                )
            if tier is not None or model_provider is not None or model is not None:
                raise services.CliError(
                    codes.INVALID_ARGUMENT,
                    "configure the Jev model with mobe agent model configure; --tier, --provider, and --model are not accepted",
                )
            if resume is not None:
                raise services.CliError(
                    codes.INVALID_ARGUMENT,
                    "jev has no persistent session; start with its saved binding",
                )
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
        daemon_decides = harness_kind in {"claude", "agy"} and (model_provider or "").strip() != ""
        try:
            validate_model_selection(
                harness_kind, None if daemon_decides else model_provider, model,
                context=f"mobe agent start --name {name}",
                effort=effort,
                args=runtime_args,
            )
        except ModelProviderError as error:
            raise services.CliError(codes.INVALID_ARGUMENT, str(error)) from error
        from mobe.daemon import declare
        from mobe.kernel import Capability, SupportLevel

        attach_mechanism = None
        attach = declare(harness_kind, headless=False).get(Capability.INTERACTIVE_ATTACH)
        if attach is not None and attach.level is SupportLevel.NATIVE:
            attach_mechanism = attach.mechanism
        has_screen = attach_mechanism in {"channel", "extension", "app_server", "launch_args"}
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
        for option, explicit in (("--provider", model_provider), ("--model", model)):
            if explicit is not None and any(
                value == option or value.startswith(f"{option}=")
                for value in runtime_args
            ):
                raise services.CliError(
                    codes.INVALID_ARGUMENT,
                    f"{option} was supplied both as a mobe option and after '--'",
                )
        resolved_cwd = _resolved_agent_cwd(name, cwd)
        if resume is not None:
            if harness_kind not in {"claude", "pi", "codex"}:
                raise services.CliError(
                    codes.INVALID_ARGUMENT,
                    f"{harness_kind} has no session to resume; run the command again without --resume",
                )
            if not resume.strip():
                raise services.CliError(
                    codes.INVALID_ARGUMENT, "--resume requires a session id"
                )
            if attach_mechanism == "app_server" and cwd is not None:
                resolved_cwd = _resolved_interactive_resume_cwd(name, cwd)
        params: JsonObject = {"name": name, "harness": harness_kind}
        for key, value in (("member", member), ("nickname", nickname), ("provider", model_provider),
                           ("model", model), ("effort", effort)):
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
        started = _request_start(services, "agent.start", params, ignore_stored_args=ignore_stored_args, timeout=timeout, tier=tier)
        if isinstance(started, dict):
            for warning in started.get("warnings", ()):
                if isinstance(warning, str):
                    warn(warning, json_output=json_output)
            if not json_output:
                started = {key: value for key, value in started.items() if key != "warnings"}
        if has_screen:
            from mobe.cli.commands.agent.tui import member_terminal

            if not isinstance(started, dict):
                raise services.CliError(codes.INVALID_RESPONSE, "Invalid agent start receipt.")
            if plugin_warnings:
                from mobe.cli.commands.agent.runtime.interactive import _with_plugin_warnings

                started = _with_plugin_warnings(dict(started), plugin_warnings)
            try:
                return member_terminal(name, member, json_output=json_output, started=started, detach=detach)
            except Exception as error:
                warn(f"The Agent has started, but its screen could not be opened: {error} "
                     "Do not start it again; open it with the attach command in this answer.", json_output=json_output)
                return member_terminal(name, member, json_output=json_output, started=started, detach=True)
        return started

    services.runtime.execute(operation, json_output=json_output)
