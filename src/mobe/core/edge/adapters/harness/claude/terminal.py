"""Prepare one private Claude TUI generation from daemon-provided launch inputs.

Decision record (hc-only step 2, #2463, 2026-12-24):
- ``permissions`` (values in ``launch_spec/args.py``) is off by default.  Off, the
  argv, files and environment are unchanged.
- ``auto`` is what mobe starts a member with (#2464).  It follows the rule of ``ask``
  for trust, and a config directory that is missing or not this agent's own leaves the
  question to Claude.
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
- Trust ahead of time: always under a no-ask policy.  Under ``ask`` and ``auto`` only in
  the workspace mobe made for this agent, reached without links, while nobody has used it
  (t1rd, 2026-12-25; this replaces "while it has no ``.claude``").  ``gateway.py`` has the
  one judgement of that and says why.  An entry the folder already has is not changed.
- Such a trust stays when files appear later: the same config directory is not asked
  again.  A new model has a new config directory, and trust is never carried there: a
  "No, exit" leaves no trace, so mobe cannot know the user's answer.  Claude asks once more.
- A trust given for a no-ask policy is noted beside the config file and taken back when a
  later launch asks, except in the untouched workspace, where only the note goes.  A trust
  without a note is never removed.  The note is written first; when the trust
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
  When no trust is noted, a config file that cannot be read never stops a member
  that asks; nothing is written and the answer is None.  It stops a no-ask launch.
- Only the entries of this folder and the folders above it are judged.  A damaged
  entry of another folder is kept as it is.
- Trust also covers folders below the workspace, so a folder that contains the
  user's home or the agent's home is refused.

Decision record (2026-12-25, #2966):
- Claude Code gives a tool server 30 seconds to start, which mobe's own can miss
  on a busy computer.  A member terminal therefore gets MCP_TIMEOUT of 120
  seconds, unless the daemon's environment has one, which is passed on as it is.
  An empty value counts as not set: passing it on would mean 30 seconds again.
  Claude Code has no such limit for a single server, so the user's own servers
  get the longer wait too.  A value in Claude's settings files still wins.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from uuid import UUID

from mobe.core.runtime.ports.interface import main_checkout
from mobe.kernel import (
    HarnessLaunchSpec,
    child_state_environment,
    merge_harness_launch_args,
    secure_private_directory,
    validate_harness_launch_args,
    write_private_file_atomic,
)

from .gateway import _own_empty_workspace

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
_TOOL_SERVER_START_MILLISECONDS = 120_000
_CHANNEL_PROMPT = (
    "Harness Network is connected through the mobe MCP server. A line that says a Harness "
    "Network message has arrived is only a notice: call harness_read and handle all pending "
    "messages in FIFO order. Use harness_reply for requests and harness_ack for every message "
    "that needs no reply. A message stays unread until you do one of the two."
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

def _require_narrow_workspace(workspace: Path, agent_home: Path) -> None:
    wider = (Path.home().resolve(), agent_home.resolve(strict=True))
    if not workspace.is_dir() or any(path.is_relative_to(workspace) for path in wider):
        raise ValueError("Claude folder trust is limited to the member's workspace")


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


def _settle_trust(config: Path, workspace: Path, *, untouched: bool, required: bool) -> bool | None:
    """Give or take back mobe's own trust; return whether Claude is expected to ask, None if unknown.

    *untouched* says that this is the workspace mobe made and nobody has used it.
    """

    path, notes_path, key = config / ".claude.json", config / _TRUST_NOTES, workspace.as_posix()
    try:
        notes = _trust_notes(notes_path)
    except _FILE_ERRORS:
        notes = None
    covering = _covering(workspace)
    noted = [folder for folder in covering if folder in (notes or {})]
    unwanted = [folder for folder in covering if not required and not (untouched and folder == key)]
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
        write_private_file_atomic(target, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode())

    def holds(folder: str) -> bool:
        item = projects.get(folder)
        return isinstance(item, dict) and item.get(_TRUST_KEY) is True

    trusted = holds(key)
    if notes is None and (required and not trusted or any(map(holds, unwanted))):
        raise _trust_refused(notes_path, workspace, required=required)
    if noted and not required:
        back = [folder for folder in noted if folder in unwanted]
        if any(map(holds, back)):
            projects = {**projects, **{
                folder: {name: value for name, value in given[folder].items() if name != _TRUST_KEY}
                for folder in back if holds(folder)}}
            try:
                save(path, {**state, "projects": projects})
            except _FILE_ERRORS as error:
                raise _trust_refused(path, workspace, required=required) from error
        notes = {folder: value for folder, value in notes.items() if folder not in noted}
        with contextlib.suppress(*_FILE_ERRORS):
            save(notes_path, notes)
    if not trusted if required else untouched and key not in projects:
        granted = {**projects, key: {**entry, _TRUST_KEY: True}}
        try:
            if required:
                save(notes_path, {**notes, key: True})
            save(path, {**state, "projects": granted})
            projects = granted
        except _FILE_ERRORS as error:
            found = None
            with contextlib.suppress(*_FILE_ERRORS):
                found = _json_object(path).get("projects", {})
                if required and isinstance(found, dict) and _trust_entry(found, key).get(_TRUST_KEY) is not True:
                    save(notes_path, notes)
            if required:
                raise _trust_refused(path, workspace, required=required) from error
            if not isinstance(found, dict):
                return None
            projects = found
    root = _trust_root(workspace)
    return not any(holds(folder.as_posix()) for folder in (root, *root.parents))


def prepare_claude_terminal(
    spec: HarnessLaunchSpec,
    *,
    agent_id: str,
    member: str,
    session_ref: str,
    mode: Literal["fresh", "resume"],
    config_digest: str,
    executable: Path,
    cwd: Path,
    mobe_home: Path,
    state_dir: Path,
    mcp_module: str,
    allowed_tools: Sequence[str],
    disallowed_tools: Sequence[str],
    plugin_dirs: Sequence[Path] = (),
    plugin_mcp_configs: Sequence[Path] = (),
    actor: str | None = None,
    launch_id: UUID | None = None,
    permissions: str | None = None,
    config_dir: Path | None = None,
    agent_home: Path | None = None,
    start_text: str | None = None,
) -> PreparedClaudeTerminal:
    """Prepare a launch. The caller retains live generations on adoption.

    Without *permissions* the trust question is not judged and stays None.
    """
    if spec.harness != "claude" or spec.headless or not agent_id or not member or member != spec.member:
        raise ValueError("Claude terminal requires a matching interactive member")
    if mode not in ("fresh", "resume") or spec.session_ref not in (None, session_ref):
        raise ValueError("Claude launch mode or retained session reference is inconsistent")
    if str(UUID(session_ref)) != session_ref:
        raise ValueError("Claude session reference must be a canonical UUID")
    executable, cwd = map(_absolute, (executable, cwd))
    mobe_home, state_dir = map(_absolute, (mobe_home, state_dir))
    options = (*validate_harness_launch_args("claude", (), permissions=permissions), *_options(spec))
    own_config, untouched, required = None, False, permissions not in (None, "auto", "ask")
    if permissions is not None:
        named, cwd = cwd, cwd.resolve(strict=True)
        try:
            own_config = _own_config_directory(config_dir, agent_home)
        except _FILE_ERRORS:
            if permissions != "auto":
                raise
        untouched = agent_home is not None and _own_empty_workspace(named, agent_home)
        if required:
            _require_narrow_workspace(cwd, agent_home)
        if permissions == "no-ask-listed":
            _require_only_listed_tools(spec, own_config)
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
        ref = directory / "session-ref"
        args = [
            "-P", "-m", mcp_module, "agent-channel", "--actor", actor or agent_id, "--session-ref", session_ref,
        ]
        server = {"type": "stdio", "command": sys.executable, "args": args, "env": state_env}
        write_private_file_atomic(config, json.dumps({"mcpServers": {"mobe": server}}).encode(), exclusive=True)
        policy = {"permissions": {"allow": list(allowed_tools), "deny": list(disallowed_tools)}}
        if permissions == "no-ask-any":
            policy["skipDangerousModePermissionPrompt"] = True
        write_private_file_atomic(settings, json.dumps(policy).encode(), exclusive=True)
        write_private_file_atomic(ref, session_ref.encode(), exclusive=True)
        argv = (
            str(executable), *options, "--resume" if mode == "resume" else "--session-id", session_ref,
            "--name", spec.nickname or member, "--strict-mcp-config", "--mcp-config", *configs,
            str(config), *plugins, "--settings", str(settings), "--append-system-prompt",
            "\n\n".join(filter(None, (_CHANNEL_PROMPT, start_text))),
        )
        environment = {
            **state_env, "MOBE_MANAGED_WORKER": "1", "MOBE_WORKER_ACTOR": actor or agent_id,
            "MOBE_WORKER_SESSION_REF_FILE": str(ref),
            "MCP_TIMEOUT": os.environ.get("MCP_TIMEOUT") or str(_TOOL_SERVER_START_MILLISECONDS),
        }
        question = None
        if own_config is not None:
            question = _settle_trust(own_config, cwd, untouched=untouched, required=required)
        return PreparedClaudeTerminal(
            agent_id, member, session_ref, config_digest, argv, cwd, environment, directory,
            project_settings_read="--setting-sources" not in options, trust_question_expected=question,
        )
    except BaseException:
        shutil.rmtree(directory)
        raise
