# Decision record (file header; no inline comments by repository rule):
# - Nothing registers this module. The product still refuses agy in a terminal
#   (capabilities row ("agy", False)); wiring it up is a later step.
# - The member gets a private HOME, so every agy file this module touches is
#   below <home>/.gemini. The headless ACP driver instead passes --gemini-dir
#   with the session root; --gemini-dir has only been seen on `agy acp`, not the
#   TUI. A private HOME does not isolate the system key store: agy is documented
#   (not measured) to read its sign-in from the OS keyring first, and /logout
#   there purges it.
# - Measured in a terminal, agy 1.6.3: --model, --mode, --resume <id>. Everything
#   else below is from the vendor docs and measured by nobody here:
#     --conversation <id> (--resume is its alias since 1.5.16); --effort,
#     --sandbox, --agent, --add-dir, --log-file.
#     <home>/.gemini/config/mcp_config.json; that agy reads it under an
#     overridden HOME and offers the tools is not measured either.
#     <home>/.gemini/antigravity-cli/conversations/, SQLite .db files. A trial
#     also searched .pb, so any entry named by a canonical UUID counts.
#     <home>/.gemini/antigravity-cli/cache/last_conversations.json maps a
#     workspace to its latest conversation id only; no reader for it exists here.
#     trustedWorkspaces in <home>/.gemini/antigravity-cli/settings.json holds
#     folder trust; this module does not prepare it.
# - Stored arguments that only the ACP driver understands, the no-ask flag,
#   --mode accept-edits (it edits without asking) and --log-file (it writes any
#   host file) are refused. Model or effort given twice, or differently by mobe
#   and the stored arguments, is refused. Nothing is silently dropped.
# - --add-dir, --sandbox and --agent are kept, as Claude keeps --add-dir. They
#   carry permission and must be on the "do not ask" lists before agy gets that
#   choice.
# - Provider keys are refused although agy documents API key sign-in: a terminal
#   member uses agy's own sign-in. The token is copied into the private HOME; it
#   is not an argument or variable.
# - The token copy deletes its target when the source has no token, so before
#   any write this module refuses the user's own home or agy directory as member
#   home or sign-in source, and a target that is the source. "User home" is the
#   one the daemon process sees (Path.home()). Folders are compared as files on
#   disk, never by name, so paths with . or .. are refused. The gap between the
#   last check and the copy can only be used by someone who already works as this
#   user.
# - agy chooses the conversation id after it starts. Discovery counts the ids
#   stored in this home that were not there before the launch. A candidate whose
#   workspace is unknown or contradictory is ambiguous, because "none yet" would
#   let a caller start over and lose it.
# - The caller must start members of one home one after the other, each until its
#   conversation is found. Whether sub-agent conversations can be told apart is a
#   step 0 question; until then more than one candidate stays ambiguous.
# - Resuming a conversation created by `agy acp` is UNKNOWN (design step 0), so
#   only a conversation known to be terminal-made is resumed.
# - agy reports "not signed in" for a moment while starting; that is left to the
#   status reader, not handled at launch.
"""Prepare an agy terminal launch and find the conversation agy opened."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from uuid import UUID

from mobe.core.edge.adapters.harness.agy.native_env import (
    AGY_CLI_STATE_DIRNAME,
    AGY_OAUTH_TOKEN_FILENAME,
    sync_agy_oauth_token,
)
from mobe.kernel import (
    HarnessLaunchSpec,
    PrivateAccessUnsupported,
    child_state_environment,
    inspect_private_file,
    merge_harness_launch_args,
    read_private_file,
    secure_private_directory,
    validate_harness_launch_args,
    write_private_file_atomic,
)

_REFUSED_OPTIONS = frozenset({
    "--append-system-prompt", "--dangerously-skip-permissions", "--disable-telemetry",
    "--include-default-customizations", "--log-file", "--process-per-session",
})
_TERMINAL_MODES = frozenset({"default", "plan"})
_MCP_SERVER_KEYS = frozenset({"type", "command", "args", "env"})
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
    raw = os.fspath(path)
    parts = raw.replace(os.altsep, os.sep).split(os.sep) if os.altsep else raw.split(os.sep)
    if not Path(raw).is_absolute() or "\x00" in raw or {".", ".."} & set(parts):
        raise ValueError("agy launch paths must be absolute, without . or ..")
    return Path(raw)


def _same_directory(first: Path, second: Path) -> bool:
    try:
        return os.path.samefile(first, second)
    except (FileNotFoundError, NotADirectoryError):
        return False


def _require_private(what: str, check: Callable[[Path], object], path: Path) -> None:
    try:
        check(path)
    except FileNotFoundError:
        return
    except PrivateAccessUnsupported as error:
        raise ValueError(f"agy {what} is not private: {error}") from error


def _refuse_user_folders(*folders: Path) -> None:
    user = Path.home()
    own = (user, user / _GEMINI_DIRNAME / AGY_CLI_STATE_DIRNAME)
    if any(_same_directory(folder, mine) for folder in folders for mine in own):
        raise ValueError("agy must not use the user's own home or agy directory for a member")


def _make_private(what: str, path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"agy {what} is not private: it is a link")
    _require_private(what, lambda folder: secure_private_directory(folder, create=True), path)


def _check_sign_in(home: Path, native_root: Path) -> None:
    """Refuse a token copy that could reach the user's files or lose the source."""
    gemini = home / _GEMINI_DIRNAME
    target = gemini / AGY_CLI_STATE_DIRNAME
    _refuse_user_folders(home, native_root, target)
    if _same_directory(target, native_root):
        raise ValueError("agy token target must not be the sign-in source directory")
    for what, folder in (
        ("member home", home), ("member .gemini", gemini), ("token folder", target),
        ("sign-in source", native_root),
    ):
        _require_private(what, secure_private_directory, folder)
    for what, folder in (("sign-in token", native_root), ("member token", target)):
        _require_private(what, inspect_private_file, folder / AGY_OAUTH_TOKEN_FILENAME)


def _conversation_id(value: str) -> str | None:
    """The canonical lower-case form of a conversation id, or None for other names."""
    try:
        canonical = str(UUID(value))
    except ValueError:
        return None
    return canonical if canonical == value.lower() else None


def _values(args: tuple[str, ...], name: str) -> Iterator[str]:
    for index, token in enumerate(args):
        key, inline, value = token.partition("=")
        if key == name:
            yield value if inline else args[index + 1]


def _options(spec: HarnessLaunchSpec) -> tuple[str, ...]:
    stored = validate_harness_launch_args("agy", spec.args)
    refused = {token.partition("=")[0] for token in stored} & _REFUSED_OPTIONS
    if set(_values(stored, "--mode")) - _TERMINAL_MODES:
        refused |= {"--mode"}
    if refused:
        raise ValueError(f"stored agy options cannot be used in a terminal: {', '.join(sorted(refused))}")
    explicit = []
    for name, chosen in (("--model", spec.model), ("--effort", spec.effort)):
        given = list(_values(stored, name))
        if len(given) > 1 or (chosen and given and given[0] != chosen):
            raise ValueError(f"agy {name} was given more than once")
        if chosen:
            explicit.extend((name, chosen))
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
    if _conversation_id(session_ref) != session_ref:
        raise ValueError("agy conversation id must be a canonical UUID")
    if session_origin != "terminal":
        raise AgyResumeUnsupportedError(
            "this agy conversation was not made in a terminal; whether an ACP session "
            "can be resumed in a terminal is unknown, so start a new one"
        )
    return ("--conversation", session_ref)


def _tool_server(mcp_server: Mapping[str, object]) -> dict[str, object]:
    command, args, env = mcp_server.get("command"), mcp_server.get("args"), mcp_server.get("env")
    if (
        set(mcp_server) - _MCP_SERVER_KEYS
        or mcp_server.get("type", "stdio") != "stdio"
        or not isinstance(command, str) or not command
        or not (args is None or isinstance(args, (list, tuple)) and all(isinstance(item, str) for item in args))
        or not (env is None or isinstance(env, Mapping)
                and all(isinstance(item, str) for pair in env.items() for item in pair))
    ):
        raise ValueError("agy MCP config needs a stdio server with a command, text args and text env")
    return {key: mcp_server[key] for key in ("command", "args", "env") if key in mcp_server}


def _tool_config(path: Path, server: dict[str, object]) -> bytes:
    try:
        document = json.loads(read_private_file(path)[0])
    except FileNotFoundError:
        document = {}
    except PrivateAccessUnsupported as error:
        raise ValueError(f"existing agy MCP config is not private: {error}") from error
    except ValueError as error:
        raise ValueError("existing agy MCP config is not valid JSON") from error
    servers = document.get("mcpServers", {}) if isinstance(document, dict) else None
    if not isinstance(servers, dict):
        raise ValueError("existing agy MCP config has an unexpected shape")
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
        ref = _conversation_id(entry.name.partition(".")[0])
        if ref is not None and not entry.is_symlink():
            found.add(ref)
    return frozenset(found)


def _same_folder(first: Path, second: Path) -> bool:
    return _same_directory(first, second) or first.resolve() == second.resolve()


def find_agy_conversation(
    conversations: Iterable[AgyConversation], *, home: Path, before: frozenset[str], workspace: Path,
) -> AgyDiscovery:
    """Pick the one conversation opened since the launch in this workspace, or none."""
    records = tuple(conversations)
    matches, unknown = [], False
    for ref in sorted(list_agy_conversations(home) - {item.lower() for item in before}):
        folders = [item.workspace for item in records if item.session_ref.lower() == ref]
        if not folders or None in folders or not all(_same_folder(folders[0], item) for item in folders[1:]):
            unknown = True
        elif _same_folder(folders[0], workspace):
            matches.append(ref)
    if not matches and not unknown:
        return AgyDiscovery("none")
    if len(matches) != 1 or unknown:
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
    server = _tool_server(mcp_server)
    executable, cwd, home, native_root = map(_absolute, (executable, cwd, home, native_root))
    if not home.is_dir():
        raise ValueError("agy member home must already exist")
    _refuse_user_folders(home, native_root)
    _require_private("member home", secure_private_directory, home)
    state_env = child_state_environment(_absolute(mobe_home), _absolute(state_dir))
    gemini = home / _GEMINI_DIRNAME
    config = gemini / "config" / "mcp_config.json"
    _make_private("member .gemini", gemini)
    _make_private("tool config folder", config.parent)
    _make_private("token folder", gemini / AGY_CLI_STATE_DIRNAME)
    _check_sign_in(home, native_root)
    write_private_file_atomic(config, _tool_config(config, server))
    _check_sign_in(home, native_root)
    sync_agy_oauth_token(native_root=native_root, session_root=gemini)
    environment = {
        **state_env, "HOME": str(home), "USERPROFILE": str(home),
        "MOBE_MANAGED_WORKER": "1", "MOBE_WORKER_ACTOR": actor,
    }
    return PreparedAgyTerminal(
        agent_id, (str(executable), *options, *resume), cwd, environment, list_agy_conversations(home),
    )
