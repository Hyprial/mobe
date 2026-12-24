"""Prepare one private Claude TUI generation from daemon-provided launch inputs.

Decision record (hc-only step 2, #2463, 2026-12-24):
- ``permissions`` (values in ``launch_spec/args.py``) is off by default and no
  caller passes it.  Off, the argv, files and environment are unchanged.
- ``--dangerously-skip-permissions`` makes Claude ignore allow rules.  Whether
  the user limited the tools is the caller's answer (t1rd, 2026-12-24): it
  passes ``no-ask-listed`` when the user changed the allow list or when that is
  unknown, and ``no-ask-any`` otherwise.  The list is not judged here.  Deny
  rules reach the settings file in every mode.
- ``no-ask-listed`` has to mean "only these tools, and reading files in its
  folder"; Claude reads there without a rule.  ``--agents`` and ``--add-dir`` are
  refused with it, because they add tools or folders.  Claude also reads the
  settings file of the agent's own config directory, so allow rules, further
  folders or hooks in it, or a file that cannot be read, refuse the launch.
- The bypass warning is answered in this generation's own settings file.
- Claude has no trust flag.  Trust is one key in ``.claude.json`` of the config
  directory, which has to lie inside this agent's home; without such a
  directory the launch is refused, because Claude would use the user's file.
- Trust ahead of time (t1rd, 2026-12-24): always under a no-ask policy.  Under
  ``ask`` only in the workspace mobe made for this agent, and only while it has
  no ``.claude``, because trust also turns on the project's own allow rules.
  This is judged at every launch.  Elsewhere Claude asks the user once.
- Trust outlives a launch, so a trust given here is noted beside the config file
  and taken back when a later launch may not give it.  A trust without a note is
  the user's own and is never removed.  The note is written first; when the trust
  cannot be written after it, the old note is put back, but only when the config
  file shows no trust, because a write can fail after the file was replaced.  When
  a trust was taken back and its note cannot be removed, a trust the user gives
  later is taken back once, which costs one more question.
- A trust covers the folders below it, and for a worktree the main checkout's
  trust counts, so a launch that asks takes back every noted trust that covers
  the folder, not only the folder's own.  All members of an agent share the config file: when
  another member works in the folder above without asking, its trust goes too
  and its next start gives it again.  Until a member that asks starts below it
  the next time, that trust covers the folder below.  Only the trust key is
  changed; a running member's own files are not touched.
- Under a policy the folder is resolved once, and ``PreparedClaudeTerminal.cwd`` is
  the resolved path.  The caller starts the program there, so a link that changes
  afterwards cannot move it out of the folder that was judged.  Without a policy
  the folder stays as the caller spelled it.
- Only the workspace itself is written.  Claude looks trust up by the Git root
  (for a worktree, the main checkout), so its question may still appear there;
  ``trust_question_expected`` says so.
- mobe's own note is read first.  When it says that mobe gave a trust that covers
  the folder, or cannot be read itself, and that trust cannot be taken back, the
  launch is refused, also under ``ask``: the folder would stay trusted without the
  user.
  When mobe gave no trust, a config file that cannot be read never stops a member
  that asks; nothing is written and the answer is None.  It stops a no-ask launch.
- Only the entries of this folder and the folders above it are judged.  A damaged
  entry of another folder is kept as it is.
- Trust also covers folders below the workspace, so a folder that contains the
  user's home or the agent's home is refused.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import shutil
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from uuid import UUID

from mobe.core.runtime.ports.interface import main_checkout, require_agent_workspace
from mobe.kernel import (
    HarnessLaunchSpec,
    child_state_environment,
    merge_harness_launch_args,
    secure_private_directory,
    validate_harness_launch_args,
    write_private_file_atomic,
)

_MANAGED_OPTIONS = frozenset({
    "--allowed-tools", "--allowedTools", "--dangerously-load-development-channels",
    "--dangerously-skip-permissions", "--disallowed-tools", "--disallowedTools",
    "--mcp-config", "--permission-mode", "--plugin-dir", "--setting-sources",
    "--settings", "--strict-mcp-config",
})
_BEYOND_THE_LIST = ("--agents", "--add-dir")
_TRUST_KEY = "hasTrustDialogAccepted"
_TRUST_NOTES = "mobe-folder-trust.json"
_FILE_ERRORS = (OSError, RuntimeError, ValueError)
_CHANNEL_PROMPT = (
    "Harness Network is connected through the mobe MCP server. When a Harness channel "
    "notification arrives, call harness_read and handle pending messages in FIFO order. "
    "Use harness_reply for requests and harness_ack when no reply is required. "
    "Read the message body from harness_read."
)


@dataclass(frozen=True, slots=True)
class PreparedClaudeTerminal:
    agent_id: str
    member: str
    session_ref: str
    config_digest: str
    argv: tuple[str, ...] = field(repr=False)
    cwd: Path = field(repr=False)
    environment: dict[str, str] = field(repr=False)
    directory: Path = field(repr=False)
    project_settings_read: bool = True
    trust_question_expected: bool | None = None

    def cleanup(self) -> None:
        """Release only this generation's files after its program has ended."""
        try:
            shutil.rmtree(self.directory)
        except FileNotFoundError:
            if self.directory.exists():
                raise


def _absolute(path: Path) -> Path:
    path = Path(path)
    if not path.is_absolute() or "\x00" in str(path):
        raise ValueError("Claude launch paths must be absolute")
    return path


def _options(spec: HarnessLaunchSpec) -> tuple[str, ...]:
    stored = validate_harness_launch_args("claude", spec.args)
    if any(token.partition("=")[0] in _MANAGED_OPTIONS for token in stored):
        raise ValueError("stored Claude options conflict with the daemon launch policy")
    explicit = []
    if spec.model:
        explicit.extend(("--model", spec.model))
    if spec.effort:
        explicit.extend(("--effort", spec.effort))
    return merge_harness_launch_args(
        stored, validate_harness_launch_args("claude", tuple(explicit)), harness="claude"
    )


def _own_config_directory(config_dir: Path | None, agent_home: Path | None) -> Path:
    if config_dir is None or agent_home is None:
        raise ValueError("Claude folder trust requires this agent's own config directory")
    config, home = _absolute(config_dir), _absolute(agent_home).resolve(strict=True)
    resolved = config.resolve(strict=True)
    if config.is_symlink() or resolved == home or not resolved.is_relative_to(home):
        raise ValueError("Claude config directory does not belong to this agent")
    return resolved


def _trust_ahead(
    cwd: Path, agent_home: Path, *, permissions: str, mobe_workspace: bool, workspace_root: Path | None
) -> bool:
    """Whether this launch may answer Claude's trust question for the user."""

    if mobe_workspace:
        if workspace_root is None:
            raise ValueError("Claude needs this agent's workspace folder to prove that mobe made it")
        require_agent_workspace(cwd, _absolute(workspace_root))
    workspace, home = cwd.resolve(strict=True), agent_home.resolve(strict=True)
    if permissions == "ask" and (not mobe_workspace or os.path.lexists(workspace / ".claude")):
        return False
    if not workspace.is_dir() or any(path.is_relative_to(workspace) for path in (Path.home().resolve(), home)):
        raise ValueError("Claude folder trust is limited to the member's workspace")
    return True


def _json_object(path: Path) -> dict:
    if path.is_symlink():
        raise ValueError("Claude config file must be a regular file")
    value = json.loads(path.read_bytes()) if path.exists() else {}
    if not isinstance(value, dict):
        raise ValueError("Claude config file has an unexpected shape")
    return value


def _require_only_listed_tools(spec: HarnessLaunchSpec, config: Path) -> None:
    """Refuse a launch whose options or user settings allow more than the member's list."""

    advice = "or let this member ask."
    typed = {token.partition("=")[0] for token in spec.args}
    for option in _BEYOND_THE_LIST:
        if option in typed:
            raise ValueError(
                f"Claude cannot run without asking and with a tool list while {option} is set, because {option} "
                f"allows more than the list. Remove {option}, {advice}"
            )
    path = config / "settings.json"
    try:
        settings = _json_object(path)
        rules = settings.get("permissions", {})
        if not isinstance(rules, dict):
            raise ValueError("Claude config file has an unexpected shape")
    except _FILE_ERRORS as error:
        raise ValueError(
            f"Claude cannot run without asking and with a tool list, because {path} cannot be read and may allow "
            f"more than the list. Make it a readable file with valid JSON, {advice}"
        ) from error
    found = [f"permissions.{name}" for name in ("allow", "additionalDirectories") if rules.get(name)]
    found += ["hooks"] if settings.get("hooks") else []
    if found:
        raise ValueError(
            f"Claude cannot run without asking and with a tool list, because {path} has {' and '.join(found)}, "
            f"which allow more than the list. Remove them there, {advice}"
        )


def _trust_root(workspace: Path) -> Path:
    """The folder Claude looks trust up by: the main checkout's root, or *workspace* outside Git."""

    root = workspace
    try:
        root = next((folder for folder in (workspace, *workspace.parents) if (folder / ".git").exists()), workspace)
        return main_checkout(root) or root
    except _FILE_ERRORS:
        return root


def _covering(workspace: Path) -> tuple[str, ...]:
    """Every folder whose trust may count for *workspace*, itself first."""

    root = _trust_root(workspace)
    folders = (workspace, *workspace.parents, root, *root.parents)
    return tuple(dict.fromkeys(folder.as_posix() for folder in folders))


def _trust_notes(path: Path) -> dict:
    notes = _json_object(path)
    if any(value is not True for value in notes.values()):
        raise ValueError("Claude folder trust note has an unexpected shape")
    return notes


def _trust_entry(projects: dict, folder: str) -> dict:
    entry = projects.get(folder, {})
    if not isinstance(entry, dict):
        raise ValueError("Claude config file has an unexpected shape")
    return entry


def _trust_refused(path: Path, workspace: Path, *, required: bool) -> ValueError:
    reason = (
        "mobe cannot answer Claude's question about this folder" if required else
        "mobe may have trusted this folder, or one that covers it, earlier and cannot take that back"
    )
    return ValueError(
        f"Claude was not started in {workspace}: {reason}, because {path} cannot be read or changed. "
        "Make it a readable, writable file with valid JSON, then start the member again."
    )


def _settle_trust(config: Path, workspace: Path, *, ahead: bool, required: bool) -> bool | None:
    """Give or take back mobe's own trust; return whether Claude is expected to ask, None if unknown."""

    path, notes_path, key = config / ".claude.json", config / _TRUST_NOTES, workspace.as_posix()
    try:
        notes = _trust_notes(notes_path)
    except _FILE_ERRORS:
        notes = None
    covering = _covering(workspace)
    noted = [folder for folder in covering if folder in (notes or {})]
    unwanted = [folder for folder in covering if not required and not (ahead and folder == key)]
    try:
        state = _json_object(path)
        projects = state.get("projects", {})
        if not isinstance(projects, dict):
            raise ValueError("Claude config file has an unexpected shape")
        entry = _trust_entry(projects, key)
        given = {folder: _trust_entry(projects, folder) for folder in noted}
    except _FILE_ERRORS as error:
        if required or notes is None or noted:
            raise _trust_refused(path, workspace, required=required) from error
        return None

    def save(target: Path, value: dict) -> None:
        write_private_file_atomic(target, json.dumps(value, ensure_ascii=False, indent=2).encode())

    def holds(folder: str) -> bool:
        item = projects.get(folder)
        return isinstance(item, dict) and item.get(_TRUST_KEY) is True

    trusted = holds(key)
    if notes is None and (required and not trusted or any(map(holds, unwanted))):
        raise _trust_refused(notes_path, workspace, required=required)
    if back := [folder for folder in noted if folder in unwanted]:
        if any(map(holds, back)):
            projects = {**projects, **{
                folder: {name: value for name, value in given[folder].items() if name != _TRUST_KEY}
                for folder in back if holds(folder)}}
            try:
                save(path, {**state, "projects": projects})
            except _FILE_ERRORS as error:
                raise _trust_refused(path, workspace, required=required) from error
        notes = {folder: value for folder, value in notes.items() if folder not in back}
        with contextlib.suppress(*_FILE_ERRORS):
            save(notes_path, notes)
    if ahead and not trusted and notes is not None:
        granted = {**projects, key: {**entry, _TRUST_KEY: True}}
        try:
            save(notes_path, {**notes, key: True})
            save(path, {**state, "projects": granted})
            projects = granted
        except _FILE_ERRORS as error:
            with contextlib.suppress(*_FILE_ERRORS):
                found = _json_object(path).get("projects", {})
                if isinstance(found, dict):
                    projects = found
                    if _trust_entry(found, key).get(_TRUST_KEY) is not True:
                        save(notes_path, notes)
            if required:
                raise _trust_refused(path, workspace, required=required) from error
    root = _trust_root(workspace)
    return not any(holds(folder.as_posix()) for folder in (root, *root.parents))


def _settings(
    recovery: Path, turns: Path, allow: Sequence[str], deny: Sequence[str],
    *, mcp_module: str, turn_pulse_module: str,
) -> dict:
    recover = {"type": "command", "command": sys.executable, "args": [
        "-m", mcp_module, "claude-channel-recover", "--signal-path", str(recovery),
    ]}

    def pulse(path: Path) -> dict:
        return {"type": "command", "command": sys.executable, "args": [
            "-m", turn_pulse_module, "--signal-dir", str(path),
        ], "timeout": 5}

    return {
        "permissions": {"allow": list(allow), "deny": list(deny)},
        "hooks": {
            "SessionStart": [{"matcher": "startup|resume|clear|compact", "hooks": [recover]}],
            "UserPromptSubmit": [{"hooks": [pulse(turns / "start")]}],
            "Stop": [{"hooks": [pulse(turns)]}],
            "StopFailure": [{"hooks": [recover]}],
        },
    }


def prepare_claude_terminal(
    spec: HarnessLaunchSpec,
    *,
    agent_id: str,
    member: str,
    session_ref: str,
    mode: Literal["fresh", "resume"],
    config_digest: str,
    carrier_endpoint: Path,
    executable: Path,
    cwd: Path,
    mobe_home: Path,
    state_dir: Path,
    mcp_module: str,
    turn_pulse_module: str,
    allowed_tools: Sequence[str],
    disallowed_tools: Sequence[str],
    plugin_dirs: Sequence[Path] = (),
    plugin_mcp_configs: Sequence[Path] = (),
    actor: str | None = None,
    launch_id: UUID | None = None,
    permissions: str | None = None,
    config_dir: Path | None = None,
    agent_home: Path | None = None,
    mobe_workspace: bool = False,
    workspace_root: Path | None = None,
) -> PreparedClaudeTerminal:
    """Prepare a launch. The caller owns relay lifetime and retains live generations on adoption.

    *mobe_workspace* says that mobe made *cwd* for this agent; leave it False
    when the user named the folder or when that is unknown.  It needs
    *workspace_root*, this agent's own workspace folder, as proof.  Without
    *permissions* the trust question is not judged and stays None.
    """
    if spec.harness != "claude" or spec.headless or not agent_id or not member or member != spec.member:
        raise ValueError("Claude terminal requires a matching interactive member")
    if mode not in ("fresh", "resume") or spec.session_ref not in (None, session_ref):
        raise ValueError("Claude launch mode or retained session reference is inconsistent")
    if str(UUID(session_ref)) != session_ref:
        raise ValueError("Claude session reference must be a canonical UUID")
    executable, cwd, relay = map(_absolute, (executable, cwd, carrier_endpoint))
    mobe_home, state_dir = map(_absolute, (mobe_home, state_dir))
    options = (*validate_harness_launch_args("claude", (), permissions=permissions), *_options(spec))
    trust = None
    if permissions is not None:
        cwd = cwd.resolve(strict=True)
        trust = _own_config_directory(config_dir, agent_home), _trust_ahead(
            cwd, agent_home, permissions=permissions, mobe_workspace=mobe_workspace, workspace_root=workspace_root)
        if permissions == "no-ask-listed":
            _require_only_listed_tools(spec, trust[0])
    configs = tuple(str(_absolute(path)) for path in plugin_mcp_configs)
    plugins = tuple(arg for path in plugin_dirs for arg in ("--plugin-dir", str(_absolute(path))))
    state_env = child_state_environment(mobe_home, state_dir)
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    secure_private_directory(state_dir)
    if launch_id is None:
        directory = Path(tempfile.mkdtemp(prefix="claude-member-", dir=state_dir))
    else:
        directory = state_dir / f"claude-member-{launch_id.hex}"
        directory.mkdir(mode=0o700)
    try:
        secure_private_directory(directory, create=True)
        config, settings = directory / "mcp.json", directory / "settings.json"
        recovery, turns = directory / "recover", directory / "turns"
        ref = directory / "session-ref"
        args = [
            "-m", mcp_module, "claude-channel", "--actor", actor or agent_id, "--member", member,
            "--member-relay", str(relay), "--session-ref", session_ref, "--cwd", str(cwd),
            "--command", str(executable), "--recovery-signal", str(recovery),
            "--turn-signal-dir", str(turns),
        ]
        token = secrets.token_hex(32)
        verifier = hashlib.sha256(token.encode("ascii")).digest()
        write_private_file_atomic(directory / "member-report.sha256", verifier, exclusive=True)
        server = {"type": "stdio", "command": sys.executable, "args": args,
                  "env": {**state_env, "MOBE_MEMBER_REPORT_TOKEN": token}}
        write_private_file_atomic(config, json.dumps({"mcpServers": {"mobe": server}}).encode(), exclusive=True)
        policy = _settings(
            recovery, turns, allowed_tools, disallowed_tools,
            mcp_module=mcp_module, turn_pulse_module=turn_pulse_module,
        )
        if permissions == "no-ask-any":
            policy["skipDangerousModePermissionPrompt"] = True
        write_private_file_atomic(settings, json.dumps(policy).encode(), exclusive=True)
        write_private_file_atomic(ref, session_ref.encode(), exclusive=True)
        argv = (
            str(executable), *options, "--resume" if mode == "resume" else "--session-id", session_ref,
            "--name", spec.nickname or member, "--strict-mcp-config", "--mcp-config", *configs,
            str(config), *plugins, "--settings", str(settings), "--dangerously-load-development-channels",
            "server:mobe", "--append-system-prompt", _CHANNEL_PROMPT,
        )
        environment = {
            **state_env, "MOBE_MANAGED_WORKER": "1", "MOBE_WORKER_ACTOR": actor or agent_id,
            "MOBE_WORKER_SESSION_REF_FILE": str(ref),
        }
        question = None
        if trust is not None:
            question = _settle_trust(trust[0], cwd, ahead=trust[1], required=permissions != "ask")
        return PreparedClaudeTerminal(
            agent_id, member, session_ref, config_digest, argv, cwd, environment, directory,
            project_settings_read="--setting-sources" not in options, trust_question_expected=question,
        )
    except BaseException:
        shutil.rmtree(directory)
        raise
