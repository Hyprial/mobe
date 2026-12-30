"""Typed Codex process launch inputs shared by attended and headless paths.

Decision record (hc-only step 2, #2463, 2026-12-24):
- ``trusted_workspace`` trusts one folder through the launch's own ``-c`` value,
  so no config file is written.  ``approve_mobe_tools`` names the tools of
  mobe's own server that run without a question (#2465); its other tools and all
  other servers follow the member's approval mode.  Both default to off and belong
  to member terminals.  Codex drops a tool in the server's ``disabled_tools``
  before it asks for approval, so what the user switched off stays off.
- Trust turns on the project's ``.codex`` (config, hooks, command rules).  Under
  ``ask`` the folder is trusted ahead of time only when mobe made it and Codex
  would load no ``.codex`` for it, judged at every launch (t1rd, 2026-12-24).
- ``no-ask-any`` is refused wherever Codex would load a ``.codex``, in the
  workspace mobe made as well, because a member can create one there: until it is
  measured that a project's hooks and MCP servers stay in the sandbox, trust
  could run more than the member may (t1rd, 2026-12-24).
  Codex looks from the Git root down to the folder, and for a worktree also in
  the main checkout.  A ``.git`` folder without ``HEAD`` is no Git root to it.
- When mobe cannot tell whether such a ``.codex`` exists, it counts as found.
- ``trust_question_expected`` only forecasts Codex's question, so a config file
  that cannot be read gives None, "unknown", and never stops a launch.  Paths are
  compared as this system spells them (Windows: either slash, any case).
  Measured with 0.177.3 (2026-12-25): Codex asks only when the folder, or one
  above it up to the Git root, has ``.git`` or ``.codex``, and only
  ``trusted`` stops the question; it also asks about an ``untrusted`` folder.
- Under ``never`` Codex refuses MCP calls that need approval.  codex-cli 0.162.1
  was measured to refuse them even with this key set to ``approve``; the current
  upstream source accepts them.  Measure the installed version before use.

Decision record (#2963, 2026-12-25):
- Codex gives a tool server 30 seconds to start and does not try again, so on a
  busy computer the whole session stayed without mobe's tools (#2963).  mobe's
  own server gets 120 seconds; servers of the user keep their limits.  Codex
  names the setting startup_timeout_sec and has it since before 0.136.0, the
  oldest version mobe can start.  Measured with 0.171.0 and 0.177.3: a turn does
  not wait for the server, so turns sent before it is ready still run without
  its tools.
"""

from __future__ import annotations

import json
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from mobe.core.edge.adapters.harness.codex.launch.validation import (
    CODEX_APPROVED_MCP_SETTINGS,
)
from mobe.core.runtime.ports.interface import codex_provider_configuration, main_checkout
from mobe.kernel import HarnessLaunchSpec, parse_codex_config_args

MOBE_MCP_SERVER_NAME = "mobe"


@dataclass(frozen=True, slots=True)
class CodexLaunchInputs:
    """Provider argv plus the exact app-server session inputs they accompany."""

    provider_argv: tuple[str, ...]
    argv: tuple[str, ...]
    expected_session_flags: dict[str, object]
    environment: dict[str, str]

    def app_server_command(
        self, command: tuple[str, ...], *server_args: str
    ) -> tuple[str, ...]:
        """Place every app-server config override after the subcommand."""

        return (*command, "app-server", *self.argv, *server_args)


def parse_session_flags(argv: tuple[str, ...]) -> dict[str, object]:
    return parse_codex_config_args(argv, label="Codex provider configuration")


def _toml_key(value: str) -> str:
    bare = value.replace("_", "a").replace("-", "a")
    return value if bare.isalnum() else json.dumps(value)


def _toml_value(value: object) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return "[" + ",".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return (
            "{"
            + ",".join(
                f"{_toml_key(str(key))}={_toml_value(item)}"
                for key, item in value.items()
            )
            + "}"
        )
    raise TypeError(f"unsupported Codex launch input value {type(value).__name__}")


def _config_argv(flags: Mapping[str, object]) -> tuple[str, ...]:
    pairs: list[str] = []
    for key, value in flags.items():
        if key != "mcp_servers":
            pairs.append(f"{_toml_key(key)}={_toml_value(value)}")
            continue
        if not isinstance(value, Mapping):
            raise TypeError("Codex mcp_servers launch input must be a mapping")
        for server_name, raw_server in value.items():
            if not isinstance(raw_server, Mapping):
                raise TypeError("Codex MCP server launch input must be a mapping")
            prefix = f"mcp_servers.{_toml_key(str(server_name))}"
            for field in ("command", "args", "env", "startup_timeout_sec"):
                pairs.append(f"{prefix}.{field}={_toml_value(raw_server[field])}")
            if "tools" in raw_server:
                pairs.append(f"{prefix}.tools={_toml_value(raw_server['tools'])}")
    return tuple(part for pair in pairs for part in ("-c", pair))


def workspace_trust(cwd: Path) -> dict[str, object]:
    """The Codex setting that trusts exactly *cwd*."""

    workspace = Path(cwd).resolve(strict=True)
    if not workspace.is_dir() or Path.home().resolve().is_relative_to(workspace):
        raise ValueError("Codex folder trust is limited to the member's workspace")
    return {"projects": {str(workspace): {"trust_level": "trusted"}}}


def _git_root(workspace: Path) -> Path:
    """The folder Codex takes for the Git root of *workspace*, itself outside Git."""

    chain = (workspace, *workspace.parents)
    return next(
        (folder for folder in chain if (folder / ".git").is_file() or (folder / ".git" / "HEAD").exists()), workspace
    )


def _present(path: Path) -> bool:
    try:
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def _project_settings(cwd: Path) -> Path | None:
    """The first ``.codex`` that trusting *cwd* could activate; ValueError when that cannot be told."""

    workspace = Path(cwd).resolve(strict=True)
    try:
        root = _git_root(workspace)
        folders = [folder for folder in (workspace, *workspace.parents) if folder.is_relative_to(root)]
        main = main_checkout(root)
        return next((folder / ".codex" for folder in (*folders, *([main] if main else ()))
                     if _present(folder / ".codex")), None)
    except (OSError, ValueError) as error:
        raise ValueError(
            f"Codex cannot run without asking here, because mobe cannot tell whether this project has its own "
            f"Codex settings: {error}. Let this member ask, or choose another folder."
        ) from error


def trust_ahead(cwd: Path, *, permissions: str | None, mobe_workspace: bool) -> bool:
    """Whether a member launch may answer Codex's trust question for the user."""

    if permissions is None or permissions == "ask" and not mobe_workspace:
        return False
    try:
        settings = _project_settings(cwd)
    except ValueError:
        if permissions == "ask":
            return False
        raise
    if settings is not None and permissions != "ask":
        raise ValueError(
            f"Codex cannot run without asking here yet: this project has its own Codex settings, {settings}. "
            "They can start hooks and MCP servers, and mobe has not checked yet that these stay inside the sandbox. "
            "Let this member ask, or choose another folder without .codex."
        )
    return settings is None


def _path_key(path: object) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def trust_question_expected(cwd: Path, native_root: Path) -> bool | None:
    """Whether Codex will ask about *cwd*, by its own config and the folder; None when unknown."""

    path, workspace = native_root / "config.toml", Path(cwd).resolve(strict=True)
    try:
        root = _git_root(workspace)
        folders = [folder for folder in (workspace, *workspace.parents) if folder.is_relative_to(root)]
        if not any(_present(folder / name) for folder in folders for name in (".git", ".codex")):
            return False
        if path.is_symlink():
            return None
        projects = tomllib.loads(path.read_text(encoding="utf-8")).get("projects", {}) if path.exists() else {}
        if not isinstance(projects, dict):
            return None
        entries = [entry for wanted in dict.fromkeys(map(_path_key, (workspace, root)))
                   for folder, entry in projects.items() if _path_key(folder) == wanted]
        if not all(isinstance(entry, dict) for entry in entries):
            return None
        levels = [entry["trust_level"] for entry in entries if "trust_level" in entry]
    except (OSError, RecursionError, ValueError):
        return None
    if not all(level in ("trusted", "untrusted") for level in levels):
        return None
    return levels[:1] != ["trusted"]


def _interactive_server(
    *,
    actor: str,
    session_ref_file: Path,
    mobe_home: Path,
    state_dir: Path,
) -> dict[str, object]:
    from mobe.core.runtime.ports.interface import worker_mcp_server_config

    server = worker_mcp_server_config(
        actor=actor,
        session_ref="pending",
        mobe_home=mobe_home,
        state_dir=state_dir,
    )
    raw_args = server.get("args")
    raw_env = server.get("env")
    command = server.get("command")
    if (
        not isinstance(command, str)
        or not isinstance(raw_args, (list, tuple))
        or not isinstance(raw_env, Mapping)
    ):
        raise ValueError("interactive Codex worker channel has invalid MCP config")
    args = [str(value) for value in raw_args]
    args.extend(("--session-ref-file", str(session_ref_file)))
    env = {
        str(key): str(value)
        for key, value in sorted(raw_env.items())
        if key != "MOBE_WORKER_SESSION_REF"
    }
    return {"command": command, "args": args, "env": env, **CODEX_APPROVED_MCP_SETTINGS}


def build_codex_launch_inputs(
    spec: HarnessLaunchSpec,
    environment: Mapping[str, str],
    *,
    tool_profile: bool = False,
    member_terminal: bool = False,
    interactive_channel: Mapping[str, object] | None = None,
    allow_legacy_home_fallback: bool = True,
    trusted_workspace: Path | None = None,
    approve_mobe_tools: tuple[str, ...] = (),
) -> CodexLaunchInputs:
    """Build process ``-c`` args and the exact config/read layer they imply.

    Provider selection, the managed tool profile, and the attended
    mobe mount all pass through this one function. Interactive
    app-server provider flags follow the subcommand so Codex reports them in
    sessionFlags.
    The validator receives ``expected_session_flags`` verbatim; it never has
    to reconstruct launch intent from whichever keys Codex happened to show.
    """

    if member_terminal and spec.headless:
        raise ValueError('Codex member terminal must be attended')
    if (trusted_workspace is not None or approve_mobe_tools) and not member_terminal:
        raise ValueError('Codex permission policy requires a member terminal')
    if interactive_channel is not None and spec.headless:
        raise ValueError("interactive Codex channel requires an attended launch")

    provider_argv, provider_environment = codex_provider_configuration(
        spec,
        environment,
        allow_legacy_home_fallback=allow_legacy_home_fallback,
    )
    # Parse once here so malformed provider output is refused at the shared
    # boundary. Interactive app-server overrides must follow the subcommand;
    # otherwise Codex does not apply them to config/read.
    provider_flags = parse_session_flags(provider_argv)
    flags: dict[str, object] = (
        dict(provider_flags)
        if member_terminal or interactive_channel is not None
        else {}
    )
    if interactive_channel is not None and provider_flags:
        # A fresh agent home has no user config.toml. Custom providers do not
        # use Codex's file-backed OpenAI credential store.
        flags["cli_auth_credentials_store"] = "ephemeral"
    if interactive_channel is not None:
        required = {
            "actor",
            "session_ref_file",
            "mobe_home",
            "state_dir",
        }
        if set(interactive_channel) != required:
            raise ValueError(
                "interactive Codex channel must contain actor, session_ref_file, "
                "mobe_home, and state_dir"
            )
        flags["mcp_servers"] = {
            MOBE_MCP_SERVER_NAME: _interactive_server(
                actor=str(interactive_channel["actor"]),
                session_ref_file=Path(interactive_channel["session_ref_file"]),
                mobe_home=Path(interactive_channel["mobe_home"]),
                state_dir=Path(interactive_channel["state_dir"]),
            )
        }
        if approve_mobe_tools:
            flags["mcp_servers"][MOBE_MCP_SERVER_NAME]["tools"] = {
                name: {"approval_mode": "approve"} for name in approve_mobe_tools}
    if trusted_workspace is not None:
        flags.update(workspace_trust(trusted_workspace))
    if tool_profile:
        flags.update(
            {
                "shell_environment_policy": {"inherit": "all"},
                "allow_login_shell": False,
            }
        )
    return CodexLaunchInputs(
        provider_argv=provider_argv,
        argv=_config_argv(flags),
        expected_session_flags=flags,
        environment=provider_environment,
    )


def _option_values(args: tuple[str, ...], *options: str) -> list[str]:
    values: list[str] = []
    index = 0
    while index < len(args):
        value = args[index]
        if value in options:
            if index + 1 >= len(args) or args[index + 1].startswith("-"):
                raise ValueError(f"Codex app-server argument {value!r} needs a value")
            values.append(args[index + 1])
            index += 2
            continue
        matched = next(
            (option for option in options if value.startswith(f"{option}=")), None
        )
        if matched is not None:
            option_value = value[len(matched) + 1 :]
            if not option_value:
                raise ValueError(
                    f"Codex app-server argument {matched!r} needs a value"
                )
            values.append(option_value)
        index += 1
    return values


def _thread_execution_params(args: tuple[str, ...]) -> dict[str, object]:
    """Translate Codex CLI execution-policy flags to app-server fields."""

    from mobe.core.runtime.ports.interface import split_effort_args

    args, effort = split_effort_args("codex", args)
    value_options = {
        "--model": ("--model", "-m"),
        "--ask-for-approval": ("--ask-for-approval", "-a"),
        "--sandbox": ("--sandbox", "-s"),
    }
    flags = {
        "--approve-for-me",
        "--dangerously-bypass-approvals-and-sandbox",
    }
    consumed: set[int] = set()
    parsed: dict[str, str] = {}
    index = 0
    while index < len(args):
        argument = args[index]
        matched_name = next(
            (
                name
                for name, spellings in value_options.items()
                if argument in spellings
                or any(argument.startswith(f"{spelling}=") for spelling in spellings)
            ),
            None,
        )
        if matched_name is not None:
            values = _option_values(args, *value_options[matched_name])
            if len(values) != 1:
                raise ValueError(
                    f"Codex app-server argument {matched_name!r} must appear once"
                )
            parsed[matched_name] = values[0]
            if "=" not in argument:
                consumed.update({index, index + 1})
                index += 2
            else:
                consumed.add(index)
                index += 1
            continue
        if argument in flags:
            consumed.add(index)
        index += 1
    unsupported = [value for i, value in enumerate(args) if i not in consumed]
    if unsupported:
        raise ValueError(
            "Codex app-server argument is not supported in managed mode: "
            + ", ".join(repr(value) for value in unsupported)
        )
    if "--approve-for-me" in args and "--ask-for-approval" in parsed:
        raise ValueError(
            "Codex app-server arguments '--approve-for-me' and "
            "'--ask-for-approval' cannot be combined"
        )
    if "--dangerously-bypass-approvals-and-sandbox" in args and (
        "--ask-for-approval" in parsed or "--sandbox" in parsed
    ):
        raise ValueError(
            "Codex app-server argument '--dangerously-bypass-approvals-and-sandbox' "
            "cannot be combined with approval or sandbox overrides"
        )

    params: dict[str, object] = {}
    if effort is not None:
        params["config"] = {"model_reasoning_effort": effort}
    model = parsed.get("--model")
    if model is not None:
        params["model"] = model
    approval = parsed.get("--ask-for-approval")
    if approval is not None:
        if approval not in {"untrusted", "on-request", "never"}:
            raise ValueError(
                f"Codex app-server argument '--ask-for-approval' has invalid value {approval!r}"
            )
        params["approvalPolicy"] = approval
    sandbox = parsed.get("--sandbox")
    if sandbox is not None:
        if sandbox not in {"read-only", "workspace-write", "danger-full-access"}:
            raise ValueError(
                f"Codex app-server argument '--sandbox' has invalid value {sandbox!r}"
            )
        params["sandbox"] = sandbox
    if "--approve-for-me" in args:
        params.update(
            {"approvalsReviewer": "auto_review", "sandbox": "workspace-write"}
        )
    if "--dangerously-bypass-approvals-and-sandbox" in args:
        params.update(
            {"approvalPolicy": "never", "sandbox": "danger-full-access"}
        )
    return params
