# Decision record (file header; no inline comments by repository rule):
# - Nothing registers this module. The product still refuses agy in a terminal
#   (capabilities row ("agy", False)); wiring it up is a later step.
# - The member gets a private HOME, so every agy path used here is below
#   <home>/.gemini. The headless ACP driver instead passes --gemini-dir with the
#   session root; --gemini-dir has only been seen on `agy acp`, not the TUI.
# - Evidence for flags and paths, none of which this repository has verified
#   unless it says measured:
#     --model, --mode, --resume <id>: measured in a terminal, agy 1.6.3.
#     --conversation <id>: vendor docs (--resume is its alias since 1.5.16).
#     --effort, --sandbox, --agent, --add-dir, --log-file: vendor docs.
#     <home>/.gemini/config/mcp_config.json: vendor docs; that agy reads it under
#     an overridden HOME and offers the tools is not measured.
#     <home>/.gemini/antigravity-cli/conversations/: vendor docs. The entry
#     suffix is not settled (docs say .db, a trial also searched .pb), so any
#     entry named by a canonical UUID counts.
# - Stored arguments that only the ACP driver understands, and the no-ask flag,
#   are refused. They are never silently dropped.
# - Provider keys are refused: a terminal member uses agy's own sign-in. The
#   token is copied into the private HOME; it is not an argument or variable.
# - The token copy deletes its target when the source has no token, so before
#   any write this module refuses a member home that is the user's own home (or
#   whose agy directory is the user's) and a target that is the source. "User
#   home" is the one the daemon process sees (Path.home()).
# - agy chooses the conversation id after it starts. Discovery compares against
#   the ids present before the launch, not against file times. Where agy records
#   a conversation's workspace is UNKNOWN, so no reader for it exists here; a
#   conversation with an unknown workspace is reported as ambiguous, because
#   "none yet" would let a caller start over and lose it.
# - Resuming a conversation created by `agy acp` is UNKNOWN (design step 0), so
#   only a conversation known to be terminal-made is resumed.
# - agy reports "not signed in" for a moment while starting; that is left to the
#   status reader, not handled at launch.
# - Folder trust is not prepared: no way to do it has been measured.
"""Prepare an agy terminal launch and find the conversation agy opened."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from uuid import UUID

from mobe.core.edge.adapters.harness.agy.native_env import AGY_CLI_STATE_DIRNAME, sync_agy_oauth_token
from mobe.kernel import (
    HarnessLaunchSpec,
    child_state_environment,
    merge_harness_launch_args,
    secure_private_directory,
    validate_harness_launch_args,
    write_private_file_atomic,
)

_REFUSED_OPTIONS = frozenset({
    "--append-system-prompt", "--dangerously-skip-permissions", "--disable-telemetry",
    "--include-default-customizations", "--process-per-session",
})
_GEMINI_DIRNAME = ".gemini"
_MCP_SERVER_NAME = "mobe"


class AgyResumeUnsupportedError(ValueError):
    """The conversation is not known to be resumable in a terminal."""


@dataclass(frozen=True, slots=True)
class PreparedAgyTerminal:
    agent_id: str
    argv: tuple[str, ...] = field(repr=False)
    cwd: Path = field(repr=False)
    environment: dict[str, str] = field(repr=False)
    conversations_before: frozenset[str] = field(repr=False)


@dataclass(frozen=True, slots=True)
class AgyConversation:
    session_ref: str
    workspace: Path | None


@dataclass(frozen=True, slots=True)
class AgyDiscovery:
    status: Literal["found", "ambiguous", "none"]
    session_ref: str | None = None


def _absolute(path: Path) -> Path:
    path = Path(path)
    if not path.is_absolute() or "\x00" in str(path):
        raise ValueError("agy launch paths must be absolute")
    return path


def _same_directory(first: Path, second: Path) -> bool:
    try:
        return os.path.samefile(first, second)
    except OSError:
        return first.resolve() == second.resolve()


def _protect_tokens(home: Path, native_root: Path) -> None:
    target = home / _GEMINI_DIRNAME / AGY_CLI_STATE_DIRNAME
    user = Path.home()
    if _same_directory(home, user) or _same_directory(target, user / _GEMINI_DIRNAME / AGY_CLI_STATE_DIRNAME):
        raise ValueError("agy member home must not be the user's own home or agy directory")
    if _same_directory(target, native_root):
        raise ValueError("agy token target must not be the sign-in source directory")


def _is_conversation_id(value: str) -> bool:
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _options(spec: HarnessLaunchSpec) -> tuple[str, ...]:
    stored = validate_harness_launch_args("agy", spec.args)
    refused = sorted({token.partition("=")[0] for token in stored} & _REFUSED_OPTIONS)
    if refused:
        raise ValueError(f"stored agy options cannot be used in a terminal: {', '.join(refused)}")
    explicit = []
    if spec.model:
        explicit.extend(("--model", spec.model))
    if spec.effort:
        explicit.extend(("--effort", spec.effort))
    return merge_harness_launch_args(
        stored, validate_harness_launch_args("agy", tuple(explicit)), harness="agy"
    )


def _resume_arguments(
    spec: HarnessLaunchSpec, mode: str, session_ref: str | None, session_origin: str | None,
) -> tuple[str, ...]:
    if mode == "fresh":
        if session_ref is not None or spec.session_ref is not None:
            raise ValueError("a new agy conversation cannot be given an id")
        return ()
    if mode != "resume" or session_ref is None or spec.session_ref not in (None, session_ref):
        raise ValueError("agy launch mode or retained session reference is inconsistent")
    if not _is_conversation_id(session_ref):
        raise ValueError("agy conversation id must be a canonical UUID")
    if session_origin != "terminal":
        raise AgyResumeUnsupportedError(
            "this agy conversation was not made in a terminal; whether an ACP session "
            "can be resumed in a terminal is unknown, so start a new one"
        )
    return ("--conversation", session_ref)


def _tool_config(path: Path, mcp_server: Mapping[str, object]) -> bytes:
    command = mcp_server.get("command")
    if not isinstance(command, str) or not command:
        raise ValueError("agy MCP config needs a server command")
    if path.is_symlink():
        raise ValueError("agy MCP config must not be a symlink")
    try:
        document = json.loads(path.read_bytes()) if path.exists() else {}
    except ValueError as error:
        raise ValueError("existing agy MCP config is not valid JSON") from error
    servers = document.get("mcpServers", {}) if isinstance(document, dict) else None
    if not isinstance(servers, dict):
        raise ValueError("existing agy MCP config has an unexpected shape")
    server = {key: mcp_server[key] for key in ("command", "args", "env") if key in mcp_server}
    document["mcpServers"] = {**servers, _MCP_SERVER_NAME: server}
    return json.dumps(document).encode()


def list_agy_conversations(home: Path) -> frozenset[str]:
    """Ids of the conversations stored under this agent's own agy directory."""
    home = _absolute(home)
    store = home / _GEMINI_DIRNAME / AGY_CLI_STATE_DIRNAME / "conversations"
    if not store.is_dir() or store.resolve() != home.resolve() / store.relative_to(home):
        return frozenset()
    found = set()
    for entry in store.iterdir():
        stem = entry.name.partition(".")[0]
        if not entry.is_symlink() and _is_conversation_id(stem):
            found.add(stem)
    return frozenset(found)


def find_agy_conversation(
    conversations: Iterable[AgyConversation], *, before: frozenset[str], workspace: Path,
) -> AgyDiscovery:
    """Pick the one conversation opened since the launch in this workspace, or none."""
    new = {item.session_ref: item.workspace for item in conversations if item.session_ref not in before}
    matches = [ref for ref, cwd in new.items() if cwd == workspace]
    if not matches and None not in new.values():
        return AgyDiscovery("none")
    if len(matches) != 1 or None in new.values():
        return AgyDiscovery("ambiguous")
    return AgyDiscovery("found", matches[0])


def prepare_agy_terminal(
    spec: HarnessLaunchSpec,
    *,
    agent_id: str,
    actor: str,
    mode: Literal["fresh", "resume"],
    session_ref: str | None,
    session_origin: Literal["terminal", "acp"] | None,
    executable: Path,
    cwd: Path,
    home: Path,
    native_root: Path,
    mobe_home: Path,
    state_dir: Path,
    mcp_server: Mapping[str, object],
) -> PreparedAgyTerminal:
    """Validate everything, then write the member's sign-in copy and tool config."""
    if spec.harness != "agy" or spec.headless or not agent_id or not actor:
        raise ValueError("agy terminal requires a matching interactive member")
    if spec.model_provider is not None:
        raise ValueError("an agy terminal member supports native sign-in only")
    resume = _resume_arguments(spec, mode, session_ref, session_origin)
    options = _options(spec)
    executable, cwd, home, native_root = map(_absolute, (executable, cwd, home, native_root))
    _protect_tokens(home, native_root)
    state_env = child_state_environment(_absolute(mobe_home), _absolute(state_dir))
    gemini = home / _GEMINI_DIRNAME
    secure_private_directory(gemini, create=True)
    config = gemini / "config" / "mcp_config.json"
    secure_private_directory(config.parent, create=True)
    tools = _tool_config(config, mcp_server)
    sync_agy_oauth_token(native_root=native_root, session_root=gemini)
    write_private_file_atomic(config, tools)
    environment = {
        **state_env, "HOME": str(home), "USERPROFILE": str(home),
        "MOBE_MANAGED_WORKER": "1", "MOBE_WORKER_ACTOR": actor,
    }
    return PreparedAgyTerminal(
        agent_id, (str(executable), *options, *resume), cwd, environment, list_agy_conversations(home),
    )
