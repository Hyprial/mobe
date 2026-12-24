# Decision record (file header; no inline comments by repository rule):
# - The member gets a private HOME, so every agy file this module touches is
#   below <home>/.gemini. A private HOME does not isolate the system key store:
#   agy is documented (not measured) to read its sign-in from the OS keyring
#   first, and /logout there purges it.
# - Measured in a terminal, agy 1.6.3: --model, --mode auto, --resume <id>. The
#   rest is from the vendor docs and measured by nobody here:
#     --conversation <id> (--resume is its alias since 1.5.16); --effort,
#     --sandbox, --agent, --add-dir, --log-file.
#     <home>/.gemini/config/mcp_config.json; that agy reads it under an
#     overridden HOME and offers the tools is not measured either.
#     <home>/.gemini/antigravity-cli/conversations/, SQLite .db files. A trial
#     also searched .pb, so any entry named by a canonical UUID counts.
#     trustedWorkspaces in <home>/.gemini/antigravity-cli/settings.json holds
#     folder trust. That agy accepts an entry it did not write is assumed.
# - Starting an agent in a folder is the user's decision to trust it, so the
#   folder is added to trustedWorkspaces, as given and with links followed. agy
#   writes settings.json too: only this list and the rules below are changed.
# - agy starts with its own automatic approval, --mode auto. A stored --mode
#   default or plan asks more often and wins. The argument is added here because
#   stored arguments may not choose it.
# - agy asks before MCP tools also in auto mode (measured with 1.6.4: it stopped at
#   the first read of a message). So the tools the caller names, and only those,
#   get an allow rule each, mcp(<server>/<tool>), in the member's settings.json.
#   The form is from the vendor docs. There a deny or ask rule beats an allow rule,
#   so rules of the user win. A tool the member may not use loses its rule again.
# - auto is documented to need agy's terminal sandbox and to turn it on by itself.
#   Without one (no user namespaces, business accounts) agy starts in its default
#   mode and asks more; the allow rules count there too. Nothing is written for it.
# - Stored arguments that only the ACP driver understands, the flag that skips
#   all permission checks, --mode accept-edits (it edits without asking) and
#   --log-file (it writes any host file) are refused. Model or effort given
#   twice, or differently by mobe and the stored arguments, is refused. Nothing
#   is silently dropped.
# - Keys of a model vendor are refused although agy documents API key sign-in: a terminal
#   member uses agy's own sign-in.
# - The sign-in comes from the agent's own copy or, when the agent shares one
#   through a link, from the file the caller has checked. That file may be the
#   user's own, so it is only read. It is copied when the member has none or an
#   older one: agy renews its token in place, and a person may sign in inside the
#   terminal. A missing source therefore removes nothing.
# - Before any write this module refuses the user's own home or agy directory as
#   member home or agent sign-in folder, and a target that is the source. "User
#   home" is the one the daemon process sees (Path.home()). Folders are compared
#   as files on disk, never by name, so paths with . or .. are refused. They are
#   checked again before each file, so that a folder replaced meanwhile is
#   refused in these words and not by a file call that differs per system. The gap
#   between the last check and the copy can only be used by someone who already
#   works as this user.
# - agy chooses the conversation id and reports it nowhere. The home belongs to
#   one member and only its terminals use it. Each new start notes which
#   conversations are already stored; when a later start of the same mobe session
#   in the same folder finds exactly one more, that is the member's own and it is
#   continued. With two or more (/new, or a sub-agent that stored its own) or
#   after a change of folder nobody can tell, so a new one is started and the
#   user is told. Not seen: a person who picked an older conversation by hand.
# - A folder that cannot be read, or that loops, is never taken as "another
#   folder" or as empty: the launch is refused.
# - agy or the user may save its JSON files as 0644, so that mode is read too and
#   the file is written back as 0600. The sign-in token stays 0600 only.
# - agy is documented to read <home>/.gemini/GEMINI.md as instructions for every
#   folder. mobe's text stands there between two marker lines: agy or the user may
#   write the rest of the file. Without a text the old one is taken out again.
# - agy reports "not signed in" for a moment while starting; that is left to the
#   status reader, not handled at launch.
"""Prepare an agy terminal launch."""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from mobe.core.edge.adapters.harness.agy.native_env import (
    AGY_CLI_STATE_DIRNAME,
    AGY_OAUTH_TOKEN_FILENAME,
    sync_agy_oauth_token,
)
from mobe.core.edge.adapters.harness.agy.projection import native_sign_in_command, uses_native_sign_in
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
_ALLOW_RULE = "mcp({server}/{tool})"
_START_TEXT = re.compile(r"\n*<!-- mobe start -->\n.*?<!-- mobe end -->", re.DOTALL)
_NEW_CONVERSATION = (
    "agy started a new conversation: mobe could not tell which of the stored conversations is the last one. "
    "Use /resume in the terminal to pick an earlier one."
)
_NO_SIGN_IN = (
    "This agent has no agy sign-in of its own. If agy asks, sign in inside its terminal, "
    "or stop the agent and run '{command}'."
)


@dataclass(frozen=True, slots=True)
class PreparedAgyTerminal:
    argv: tuple[str, ...] = field(repr=False)
    cwd: Path = field(repr=False)
    environment: dict[str, str] = field(repr=False)
    warnings: tuple[str, ...] = ()
    continues: bool = False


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
    except OSError as error:
        raise ValueError(f"agy cannot compare a folder, so it refuses: {error}") from error


def _require_private(what: str, check: Callable[[Path], object], path: Path) -> None:
    try:
        check(path)
    except FileNotFoundError:
        return
    except PrivateAccessUnsupported as error:
        raise ValueError(f"agy {what} is not private: {error}") from error
    except OSError as error:
        raise ValueError(f"agy {what} cannot be checked: {error}") from error


def _refuse_user_folders(*folders: Path) -> None:
    user = Path.home()
    own = (user, user / _GEMINI_DIRNAME / AGY_CLI_STATE_DIRNAME)
    if any(_same_directory(folder, mine) for folder in folders for mine in own):
        raise ValueError("agy must not use the user's own home or agy directory for a member")


def _make_private(what: str, path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"agy {what} is not private: it is a link")
    _require_private(what, lambda folder: secure_private_directory(folder, create=True), path)


def _check_sign_in(home: Path, native_root: Path, token: Path) -> None:
    """Refuse a token copy that could reach the user's files or lose the source."""
    gemini = home / _GEMINI_DIRNAME
    target = gemini / AGY_CLI_STATE_DIRNAME
    _refuse_user_folders(home, native_root, target)
    if _same_directory(target, native_root) or _same_directory(target, token.parent):
        raise ValueError("agy token target must not be the sign-in source directory")
    for what, folder in (
        ("member home", home), ("member .gemini", gemini), ("token folder", target),
        ("sign-in source", native_root),
    ):
        _require_private(what, secure_private_directory, folder)
    for what, path in (("sign-in token", token), ("member token", target / AGY_OAUTH_TOKEN_FILENAME)):
        _require_private(what, inspect_private_file, path)


def _copy_sign_in(gemini: Path, native_root: Path, token: Path) -> bool:
    """Bring a newer sign-in to the member; whether the member now has one."""
    member = gemini / AGY_CLI_STATE_DIRNAME / AGY_OAUTH_TOKEN_FILENAME
    if token.exists() and (not member.exists() or token.stat().st_mtime_ns > member.stat().st_mtime_ns):
        sync_agy_oauth_token(native_root=native_root, session_root=gemini, source=token)
    return member.exists()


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
    merged = merge_harness_launch_args(
        stored, validate_harness_launch_args("agy", tuple(explicit)), harness="agy"
    )
    return merged if any(_values(stored, "--mode")) else (*merged, "--mode", "auto")


def _tool_server(mcp_server: Mapping[str, object]) -> dict[str, object]:
    command = mcp_server.get("command")
    args, env = mcp_server.get("args", []), mcp_server.get("env", {})
    if (
        set(mcp_server) - _MCP_SERVER_KEYS
        or mcp_server.get("type", "stdio") != "stdio"
        or not isinstance(command, str) or not command
        or not (isinstance(args, (list, tuple)) and all(isinstance(item, str) for item in args))
        or not (isinstance(env, Mapping) and all(isinstance(item, str) for pair in env.items() for item in pair))
    ):
        raise ValueError("agy MCP config needs a stdio server with a command, text args and text env")
    server: dict[str, object] = {"command": command}
    if "args" in mcp_server:
        server["args"] = list(args)
    if "env" in mcp_server:
        server["env"] = dict(env)
    return server


def _existing(what: str, path: Path) -> bytes | None:
    try:
        mode = 0o644 if stat.S_IMODE(path.lstat().st_mode) == 0o644 else 0o600
        return read_private_file(path, mode=mode)[0]
    except FileNotFoundError:
        return None
    except PrivateAccessUnsupported as error:
        raise ValueError(f"existing agy {what} is not private: {error}") from error


def _instructions(path: Path, text: str | None) -> bytes | None:
    """The instructions file with this start text; None when nothing has to be written."""
    before = (_existing("instructions", path) or b"").decode("utf-8", "surrogateescape")
    after = _START_TEXT.sub("", before)
    after = after if after.strip() else ""
    if text:
        gap = "\n\n" if after else ""
        after += f"{gap}<!-- mobe start -->\n{text}\n<!-- mobe end -->\n"
    return None if after == before else after.encode("utf-8", "surrogateescape")


def _document(what: str, path: Path) -> dict[str, object]:
    data = _existing(what, path)
    if data is None:
        return {}
    try:
        document = json.loads(data)
    except ValueError as error:
        raise ValueError(f"existing agy {what} is not valid JSON") from error
    if not isinstance(document, dict):
        raise ValueError(f"existing agy {what} has an unexpected shape")
    return document


def _tool_config(path: Path, server: dict[str, object]) -> bytes:
    document = _document("MCP config", path)
    servers = document.get("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError("existing agy MCP config has an unexpected shape")
    document["mcpServers"] = {**servers, _MCP_SERVER_NAME: server}
    return json.dumps(document).encode()


def _strings(holder: dict[str, object], key: str) -> list[str]:
    value = holder.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError("existing agy settings have an unexpected shape")
    return value


def _settings(path: Path, cwd: Path, allowed: Iterable[str], denied: Iterable[str]) -> bytes:
    """The member's settings with this folder trusted and exactly these mobe tools allowed or not."""
    document = _document("settings", path)
    known = _strings(document, "trustedWorkspaces")
    document["trustedWorkspaces"] = list(dict.fromkeys((*known, str(cwd), str(cwd.resolve()))))
    permissions = document.get("permissions", {})
    if not isinstance(permissions, dict):
        raise ValueError("existing agy settings have an unexpected shape")
    add, drop = ([_ALLOW_RULE.format(server=_MCP_SERVER_NAME, tool=tool) for tool in tools] for tools in (allowed, denied))
    rules = [rule for rule in _strings(permissions, "allow") if rule not in drop]
    document["permissions"] = {**permissions, "allow": list(dict.fromkeys((*rules, *add)))}
    return json.dumps(document).encode()


def _conversation(
    path: Path, stored: frozenset[str], session_ref: str, cwd: Path,
) -> tuple[tuple[str, ...], bytes]:
    """What this session opened, and the note to write unless exactly that one is continued."""
    note = _document("conversation note", path)
    before = note.get("before")
    opened = ()
    if note.get("sessionRef") == session_ref and isinstance(before, list):
        opened = tuple(sorted(stored - set(map(str, before))))
        if len(opened) == 1 and note.get("cwd") == str(cwd):
            return opened, b""
    return opened, json.dumps({"sessionRef": session_ref, "cwd": str(cwd), "before": sorted(stored)}).encode()


def _folder_stat(path: Path) -> os.stat_result | None:
    """None when the folder does not exist; an OSError when nobody can tell."""
    try:
        return os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None


def list_agy_conversations(home: Path) -> frozenset[str]:
    """Ids of the conversations stored under this agent's own agy directory."""
    home = _absolute(home)
    store = home / _GEMINI_DIRNAME / AGY_CLI_STATE_DIRNAME / "conversations"
    found = set()
    try:
        metadata = _folder_stat(store)
        if (
            metadata is None or not stat.S_ISDIR(metadata.st_mode)
            or store.resolve() != home.resolve() / store.relative_to(home)
        ):
            return frozenset()
        for entry in store.iterdir():
            ref = _conversation_id(entry.name.partition(".")[0])
            if ref is not None and not entry.is_symlink():
                found.add(ref)
    except (OSError, RuntimeError) as error:
        raise ValueError(f"agy conversation store cannot be read: {error}") from error
    return frozenset(found)


def prepare_agy_terminal(
    spec: HarnessLaunchSpec,
    *,
    actor: str,
    session_ref: str,
    executable: Path,
    cwd: Path,
    home: Path,
    native_root: Path,
    mobe_home: Path,
    state_dir: Path,
    mcp_server: Mapping[str, object],
    shared_token: Path | None = None,
    start_text: str | None = None,
    allowed_tools: tuple[str, ...] = (),
    denied_tools: tuple[str, ...] = (),
) -> PreparedAgyTerminal:
    """Validate everything, then write the member's sign-in copy, trust and tool config."""
    if spec.harness != "agy" or spec.headless or not actor or not session_ref:
        raise ValueError("agy terminal requires a matching interactive member")
    if not uses_native_sign_in(spec):
        raise ValueError("an agy terminal member supports native sign-in only")
    options = _options(spec)
    server = _tool_server(mcp_server)
    executable, cwd, home, native_root = map(_absolute, (executable, cwd, home, native_root))
    token = _absolute(shared_token or native_root / AGY_OAUTH_TOKEN_FILENAME)
    try:
        metadata = _folder_stat(home)
    except OSError as error:
        raise ValueError(f"agy member home cannot be checked: {error}") from error
    if metadata is None or not stat.S_ISDIR(metadata.st_mode):
        raise ValueError("agy member home must already exist")
    _refuse_user_folders(home, native_root)
    _require_private("member home", secure_private_directory, home)
    state_env = child_state_environment(_absolute(mobe_home), _absolute(state_dir))
    gemini = home / _GEMINI_DIRNAME
    config = gemini / "config" / "mcp_config.json"
    _make_private("member .gemini", gemini)
    _make_private("tool config folder", config.parent)
    _make_private("token folder", gemini / AGY_CLI_STATE_DIRNAME)
    _check_sign_in(home, native_root, token)
    settings = gemini / AGY_CLI_STATE_DIRNAME / "settings.json"
    trust = _settings(settings, cwd, allowed_tools, denied_tools)
    noted = home / "mobe-conversation.json"
    opened, note = _conversation(noted, list_agy_conversations(home), session_ref, cwd)
    resume = () if note else ("--conversation", *opened)
    warnings = (_NEW_CONVERSATION,) if note and opened else ()
    instructions = _instructions(gemini / "GEMINI.md", start_text)
    for path, data in (
        (config, _tool_config(config, server)), (settings, trust),
        (gemini / "GEMINI.md", instructions), (noted, note or None),
    ):
        if data is not None:
            _check_sign_in(home, native_root, token)
            write_private_file_atomic(path, data)
    _check_sign_in(home, native_root, token)
    if not _copy_sign_in(gemini, native_root, token):
        warnings = (*warnings, _NO_SIGN_IN.format(command=native_sign_in_command(spec.name)))
    environment = {
        **state_env, "HOME": str(home), "USERPROFILE": str(home),
        "MOBE_MANAGED_WORKER": "1", "MOBE_WORKER_ACTOR": actor,
    }
    return PreparedAgyTerminal((str(executable), *options, *resume), cwd, environment, warnings, bool(resume))
