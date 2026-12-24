"""Terminal launch preparation and session discovery for agy (not registered yet)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import MappingProxyType

import pytest

from mobe.core.edge.adapters.harness.agy import terminal
from mobe.core.edge.adapters.harness.agy.terminal import (
    AgyConversation,
    AgyResumeUnsupportedError,
    find_agy_conversation,
    list_agy_conversations,
    prepare_agy_terminal,
)
from mobe.core.runtime.harness.capabilities import Capability, SupportLevel, support
from mobe.kernel import HarnessLaunchSpec

CONVERSATION = "055a398f-db14-4c5f-abbb-1bf03f8120a7"
OTHER = "9d1c2b3a-0000-4000-8000-000000000001"
THIRD = "9d1c2b3a-0000-4000-8000-000000000002"
TOKEN = "antigravity-oauth-token"
_POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
_NEEDS_DENIAL = pytest.mark.skipif(
    os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0, reason="needs a mode that denies this account"
)


@pytest.fixture
def denied(tmp_path: Path):
    folder = tmp_path / "denied"
    (folder / "inside").mkdir(parents=True)
    folder.chmod(0)
    yield folder / "inside"
    folder.chmod(0o700)


def _loop(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(path)
    return path


def _private_file(path: Path, data: bytes) -> Path:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o600)
    return path


@pytest.fixture(autouse=True)
def _user_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("USERPROFILE", str(user))
    return user


def _user_token(user: Path) -> Path:
    return _private_file(user / ".gemini" / "antigravity-cli" / TOKEN, b"synthetic-user-token")


def _spec(**options: object) -> HarnessLaunchSpec:
    return HarnessLaunchSpec(**({"harness": "agy", "name": "reviewer", "headless": False} | options))


def _inputs(root: Path) -> dict[str, object]:
    for name in ("home", "native", "work", "mobe", "mobe/state"):
        (root / name).mkdir(mode=0o700, parents=True, exist_ok=True)
    return {
        "agent_id": "a.reviewer",
        "actor": "agent:op:node-1:reviewer",
        "mode": "fresh",
        "session_ref": None,
        "session_origin": None,
        "executable": root / "bin" / "agy",
        "cwd": root / "work",
        "home": root / "home",
        "native_root": root / "native",
        "mobe_home": root / "mobe",
        "state_dir": root / "mobe" / "state",
        "mcp_server": {"type": "stdio", "command": "python", "args": ["-m", "entry"], "env": {"MOBE_HOME": "x"}},
    }


def _prepare(root: Path, spec: HarnessLaunchSpec | None = None, **options: object):
    return prepare_agy_terminal(spec or _spec(), **(_inputs(root) | options))


def _config(root: Path) -> Path:
    return root / "home" / ".gemini" / "config" / "mcp_config.json"


def test_fresh_launch_builds_program_model_workspace_and_private_environment(tmp_path: Path) -> None:
    prepared = _prepare(tmp_path, _spec(model="gemini-4-neon-high", effort="high", args=("--sandbox",)))

    assert prepared.argv == (
        str(tmp_path / "bin" / "agy"), "--model", "gemini-4-neon-high", "--effort", "high", "--sandbox",
    )
    assert prepared.cwd == tmp_path / "work"
    assert prepared.environment == {
        "HOME": str(tmp_path / "home"),
        "USERPROFILE": str(tmp_path / "home"),
        "MOBE_HOME": str((tmp_path / "mobe").resolve()),
        "MOBE_MANAGED_WORKER": "1",
        "MOBE_WORKER_ACTOR": "agent:op:node-1:reviewer",
    }
    assert prepared.conversations_before == frozenset()


def test_launch_registers_the_mobe_tools_and_keeps_other_servers(tmp_path: Path) -> None:
    _inputs(tmp_path)
    _config(tmp_path).parent.mkdir(parents=True)
    _config(tmp_path).write_text(json.dumps({"mcpServers": {"mine": {"command": "x"}}, "other": 1}))
    _config(tmp_path).chmod(0o600)

    _prepare(tmp_path)

    written = json.loads(_config(tmp_path).read_text())
    assert written["other"] == 1
    assert written["mcpServers"]["mine"] == {"command": "x"}
    assert written["mcpServers"]["mobe"] == {"command": "python", "args": ["-m", "entry"], "env": {"MOBE_HOME": "x"}}


@pytest.mark.parametrize("content", ["not json", "[]", json.dumps({"mcpServers": []})])
def test_unreadable_tool_config_is_refused_and_left_alone(tmp_path: Path, content: str) -> None:
    _inputs(tmp_path)
    _config(tmp_path).parent.mkdir(parents=True)
    _config(tmp_path).write_text(content)
    _config(tmp_path).chmod(0o600)

    with pytest.raises(ValueError, match="MCP config"):
        _prepare(tmp_path)

    assert _config(tmp_path).read_text() == content


def test_login_token_goes_to_the_private_home_only(tmp_path: Path) -> None:
    _inputs(tmp_path)
    _private_file(tmp_path / "native" / TOKEN, b"synthetic-token")

    prepared = _prepare(tmp_path)

    copy = tmp_path / "home" / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    assert copy.read_bytes() == b"synthetic-token"
    assert "synthetic-token" not in repr(prepared.argv) + repr(prepared.environment) + _config(tmp_path).read_text()


@pytest.mark.parametrize("linked", [False, True])
def test_the_user_home_is_never_used_as_a_member_home(tmp_path: Path, _user_home: Path, linked: bool) -> None:
    token = _user_token(_user_home)
    home = _user_home
    if linked:
        home = tmp_path / "alias"
        home.symlink_to(_user_home)

    with pytest.raises(ValueError, match="user's own"):
        _prepare(tmp_path, home=home)

    assert token.read_bytes() == b"synthetic-user-token"
    assert not (_user_home / ".gemini" / "config").exists()


def test_a_member_home_linked_to_the_user_agy_directory_is_refused(tmp_path: Path, _user_home: Path) -> None:
    token = _user_token(_user_home)
    _inputs(tmp_path)
    (tmp_path / "home" / ".gemini").symlink_to(_user_home / ".gemini")

    with pytest.raises(ValueError, match="not private"):
        _prepare(tmp_path)

    assert token.read_bytes() == b"synthetic-user-token"
    assert not (_user_home / ".gemini" / "config").exists()


@pytest.mark.parametrize("linked", [False, True])
def test_the_token_is_never_copied_onto_its_own_source(tmp_path: Path, linked: bool) -> None:
    _inputs(tmp_path)
    target = tmp_path / "home" / ".gemini" / "antigravity-cli"
    target.mkdir(parents=True)
    token = target / "antigravity-oauth-token"
    token.write_bytes(b"synthetic-source-token")
    source = target
    if linked:
        source = tmp_path / "source-alias"
        source.symlink_to(target)

    with pytest.raises(ValueError, match="sign-in source"):
        _prepare(tmp_path, native_root=source)

    assert token.read_bytes() == b"synthetic-source-token"
    assert not _config(tmp_path).exists()


@pytest.mark.parametrize(
    ("stored", "match"),
    [
        (("--dangerously-skip-permissions",), "cannot be used in a terminal"),
        (("--append-system-prompt", "x"), "cannot be used in a terminal"),
        (("--disable-telemetry",), "cannot be used in a terminal"),
        (("--include-default-customizations",), "cannot be used in a terminal"),
        (("--process-per-session",), "cannot be used in a terminal"),
        (("--log-file", "/elsewhere"), "cannot be used in a terminal"),
        (("--log-file=/elsewhere",), "cannot be used in a terminal"),
        (("--mode", "accept-edits"), "cannot be used in a terminal"),
        (("--mode=accept-edits",), "cannot be used in a terminal"),
        (("--mode", "default", "--mode", "accept-edits"), "cannot be used in a terminal"),
        (("--model", "a", "--model", "a"), "more than once"),
        (("--effort", "low", "--effort=high"), "more than once"),
        (("--conversation", CONVERSATION), "--conversation"),
        (("--gemini-dir", "/elsewhere"), "--gemini-dir"),
    ],
)
def test_stored_arguments_a_terminal_cannot_honour_are_refused(
    tmp_path: Path, stored: tuple[str, ...], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        _prepare(tmp_path, _spec(args=stored))


@pytest.mark.parametrize(
    "stored",
    [("--mode", "default"), ("--mode", "plan"), ("--add-dir", "/more"), ("--sandbox",), ("--agent", "x")],
)
def test_the_permission_options_a_terminal_keeps(tmp_path: Path, stored: tuple[str, ...]) -> None:
    assert _prepare(tmp_path, _spec(args=stored)).argv[1:] == stored


@pytest.mark.parametrize(("name", "value", "other"), [("model", "a", "b"), ("effort", "low", "high")])
def test_model_and_effort_must_agree_with_the_stored_arguments(
    tmp_path: Path, name: str, value: str, other: str
) -> None:
    with pytest.raises(ValueError, match="more than once"):
        _prepare(tmp_path, _spec(**{name: value, "args": (f"--{name}", other)}))

    prepared = _prepare(tmp_path, _spec(**{name: value, "args": (f"--{name}", value)}))

    assert prepared.argv[1:] == (f"--{name}", value)


@pytest.mark.parametrize("provider", ["google", "openai"])
def test_provider_keys_never_reach_a_terminal(tmp_path: Path, provider: str) -> None:
    with pytest.raises(ValueError, match="native sign-in"):
        _prepare(tmp_path, _spec(model_provider=provider))


@pytest.mark.parametrize("options", [{"headless": True}, {"harness": "claude"}])
def test_only_a_terminal_agy_member_is_prepared(tmp_path: Path, options: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        _prepare(tmp_path, _spec(**options))


def test_resume_names_the_known_terminal_conversation(tmp_path: Path) -> None:
    prepared = _prepare(tmp_path, mode="resume", session_ref=CONVERSATION, session_origin="terminal")

    assert prepared.argv[-2:] == ("--conversation", CONVERSATION)


@pytest.mark.parametrize("origin", ["acp", None])
def test_resume_of_a_conversation_not_made_in_a_terminal_is_refused(tmp_path: Path, origin: str | None) -> None:
    with pytest.raises(AgyResumeUnsupportedError, match="ACP"):
        _prepare(tmp_path, mode="resume", session_ref=CONVERSATION, session_origin=origin)


@pytest.mark.xfail(
    strict=True,
    raises=AgyResumeUnsupportedError,
    reason="OPEN (hc-only step 0): can `agy --conversation <id>` resume a session created by `agy acp`?",
)
def test_old_acp_session_resumes_in_a_terminal(tmp_path: Path) -> None:
    prepared = _prepare(tmp_path, mode="resume", session_ref=CONVERSATION, session_origin="acp")

    assert prepared.argv[-2:] == ("--conversation", CONVERSATION)


@pytest.mark.parametrize(
    "options",
    [
        {"mode": "resume", "session_ref": None, "session_origin": "terminal"},
        {"mode": "resume", "session_ref": "--continue", "session_origin": "terminal"},
        {"mode": "fresh", "session_ref": CONVERSATION},
    ],
)
def test_inconsistent_session_inputs_are_refused(tmp_path: Path, options: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        _prepare(tmp_path, **options)


def test_listing_counts_each_conversation_once_and_skips_links(tmp_path: Path) -> None:
    store = tmp_path / "home" / ".gemini" / "antigravity-cli" / "conversations"
    store.mkdir(parents=True)
    for name in (f"{CONVERSATION}.db", f"{CONVERSATION}.db-wal", f"{CONVERSATION}.db-shm", "notes.txt"):
        (store / name).write_bytes(b"")
    (store / f"{THIRD.upper()}.pb").write_bytes(b"")
    folder = "9d1c2b3a-0000-4000-8000-000000000003"
    (store / folder).mkdir()
    (tmp_path / "foreign.db").write_bytes(b"")
    (store / f"{OTHER}.db").symlink_to(tmp_path / "foreign.db")

    assert list_agy_conversations(tmp_path / "home") == frozenset({CONVERSATION, THIRD, folder})


def test_listing_refuses_a_store_that_leaves_the_agent_home(tmp_path: Path) -> None:
    foreign = tmp_path / "foreign"
    (foreign / "antigravity-cli" / "conversations").mkdir(parents=True)
    (foreign / "antigravity-cli" / "conversations" / f"{OTHER}.db").write_bytes(b"")
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / ".gemini").symlink_to(foreign)

    assert list_agy_conversations(tmp_path / "home") == frozenset()


def _store(home: Path, *refs: str) -> Path:
    store = home / ".gemini" / "antigravity-cli" / "conversations"
    store.mkdir(parents=True, exist_ok=True)
    for ref in refs:
        (store / f"{ref}.db").write_bytes(b"")
    return home


@pytest.mark.parametrize(
    ("current", "status", "found"),
    [
        ([], "none", None),
        ([(OTHER, "work")], "none", None),
        ([(CONVERSATION, "work")], "found", CONVERSATION),
        ([(CONVERSATION.upper(), "work")], "found", CONVERSATION),
        ([(CONVERSATION, "elsewhere")], "none", None),
        ([(CONVERSATION, None)], "ambiguous", None),
        ([(CONVERSATION, "work"), (CONVERSATION, "work")], "found", CONVERSATION),
        ([(CONVERSATION, None), (CONVERSATION, "work")], "ambiguous", None),
        ([(CONVERSATION, "elsewhere"), (CONVERSATION, "work")], "ambiguous", None),
        ([(CONVERSATION, "work"), (THIRD, "elsewhere")], "found", CONVERSATION),
        ([(CONVERSATION, "work"), (THIRD, "work")], "ambiguous", None),
        ([(CONVERSATION, "work"), (THIRD, None)], "ambiguous", None),
    ],
)
def test_discovery_never_guesses(
    tmp_path: Path, current: list[tuple[str, str | None]], status: str, found: str | None
) -> None:
    home = _store(tmp_path / "home", *{ref.lower() for ref, _ in current})
    conversations = [AgyConversation(ref, None if cwd is None else tmp_path / cwd) for ref, cwd in current]

    result = find_agy_conversation(
        conversations, home=home, before=frozenset({OTHER.upper()}), workspace=tmp_path / "work"
    )

    assert (result.status, result.session_ref) == (status, found)


def test_discovery_compares_workspaces_after_following_links(tmp_path: Path) -> None:
    (tmp_path / "work").mkdir()
    (tmp_path / "alias").symlink_to(tmp_path / "work")
    home = _store(tmp_path / "home", CONVERSATION)
    conversations = [AgyConversation(CONVERSATION, tmp_path / "work")]

    result = find_agy_conversation(conversations, home=home, before=frozenset(), workspace=tmp_path / "alias")

    assert result.session_ref == CONVERSATION


def test_only_conversations_stored_in_this_home_count(tmp_path: Path) -> None:
    conversations = [AgyConversation(CONVERSATION, tmp_path / "work")]
    home = _store(tmp_path / "home")

    foreign = find_agy_conversation(conversations, home=home, before=frozenset(), workspace=tmp_path / "work")
    _store(home, THIRD)
    unreported = find_agy_conversation([], home=home, before=frozenset(), workspace=tmp_path / "work")

    assert (foreign.status, unreported.status) == ("none", "ambiguous")


@pytest.mark.parametrize(
    ("option", "value"),
    [("home", "home/missing/.."), ("native_root", "native/missing/.."), ("home", "./home"), ("cwd", "work/..")],
)
def test_paths_with_dot_segments_are_refused(tmp_path: Path, option: str, value: str) -> None:
    _inputs(tmp_path)

    with pytest.raises(ValueError, match="absolute"):
        _prepare(tmp_path, **{option: f"{tmp_path}{os.sep}{value.replace('/', os.sep)}"})

    assert not (tmp_path / "home" / ".gemini").exists()


def test_the_member_home_must_already_exist(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="member home"):
        _prepare(tmp_path, home=tmp_path / "absent")

    assert not (tmp_path / "absent").exists()


@_POSIX_ONLY
def test_the_member_home_must_be_private(tmp_path: Path) -> None:
    _inputs(tmp_path)
    (tmp_path / "home").chmod(0o755)

    with pytest.raises(ValueError, match="not private"):
        _prepare(tmp_path)

    assert not (tmp_path / "home" / ".gemini").exists()


@pytest.mark.parametrize("source", ["home", "agy", "linked"])
def test_the_user_folders_are_never_the_sign_in_source(tmp_path: Path, _user_home: Path, source: str) -> None:
    token = _user_token(_user_home)
    native_root = _user_home if source == "home" else token.parent
    if source == "linked":
        native_root = tmp_path / "source-alias"
        native_root.symlink_to(token.parent)

    with pytest.raises(ValueError, match="user's own"):
        _prepare(tmp_path, native_root=native_root)

    assert not (tmp_path / "home" / ".gemini").exists()


def _spoil(token: Path, spoiled: str, elsewhere: Path, wide: int = 0o644) -> None:
    if spoiled == "wide":
        token.chmod(wide)
    elif spoiled == "hardlink":
        os.link(token, elsewhere)
    else:
        token.rename(elsewhere)
        token.symlink_to(elsewhere)


@_POSIX_ONLY
@pytest.mark.parametrize("spoiled", ["wide", "hardlink", "symlink"])
@pytest.mark.parametrize("side", ["native", "home/.gemini/antigravity-cli"])
def test_a_token_that_is_not_private_is_neither_copied_nor_replaced(
    tmp_path: Path, side: str, spoiled: str
) -> None:
    _inputs(tmp_path)
    _private_file(tmp_path / "native" / TOKEN, b"synthetic-source-token")
    token = tmp_path / side / TOKEN
    if side != "native":
        _private_file(token, b"synthetic-old-token")
    before = token.read_bytes()
    _spoil(token, spoiled, tmp_path / "elsewhere")

    with pytest.raises(ValueError, match="not private"):
        _prepare(tmp_path)

    assert token.read_bytes() == before
    assert not _config(tmp_path).exists()


@_POSIX_ONLY
@pytest.mark.parametrize("folder", ["native", "home/.gemini/antigravity-cli"])
def test_a_token_folder_that_is_a_link_is_refused(tmp_path: Path, folder: str) -> None:
    _inputs(tmp_path)
    real = tmp_path / "real"
    token = _private_file(real / TOKEN, b"synthetic-other-token")
    linked = tmp_path / folder
    if linked.exists():
        linked.rmdir()
    linked.parent.mkdir(parents=True, exist_ok=True)
    linked.symlink_to(real)

    with pytest.raises(ValueError, match="not private"):
        _prepare(tmp_path)

    assert token.read_bytes() == b"synthetic-other-token"


def test_the_folders_are_compared_again_before_the_token_is_written(
    tmp_path: Path, _user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _user_token(_user_home)
    target = tmp_path / "home" / ".gemini" / "antigravity-cli"
    write = terminal.write_private_file_atomic

    def write_then_swap(path: Path, data: bytes) -> None:
        write(path, data)
        target.rmdir()
        target.symlink_to(token.parent)

    monkeypatch.setattr(terminal, "write_private_file_atomic", write_then_swap)

    with pytest.raises(ValueError, match="user's own"):
        _prepare(tmp_path)

    assert token.read_bytes() == b"synthetic-user-token"


def test_the_tool_file_is_written_before_the_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []
    monkeypatch.setattr(terminal, "write_private_file_atomic", lambda *_: order.append("tools"))
    monkeypatch.setattr(terminal, "sync_agy_oauth_token", lambda **_: order.append("token"))

    _prepare(tmp_path)

    assert order == ["tools", "token"]


@_POSIX_ONLY
@pytest.mark.parametrize("spoiled", ["wide", "hardlink", "symlink"])
def test_a_tool_file_that_is_not_private_is_not_read(tmp_path: Path, spoiled: str) -> None:
    _inputs(tmp_path)
    config = _private_file(_config(tmp_path), b"{}")
    _spoil(config, spoiled, tmp_path / "elsewhere", wide=0o666)
    _private_file(tmp_path / "native" / TOKEN, b"synthetic-token")

    with pytest.raises(ValueError, match="not private"):
        _prepare(tmp_path)

    assert config.read_bytes() == b"{}"
    assert not (tmp_path / "home" / ".gemini" / "antigravity-cli" / TOKEN).exists()


@pytest.mark.parametrize(
    "server",
    [
        {"command": "python", "cwd": "/elsewhere"},
        {"command": "python", "type": "http"},
        {"command": ""},
        {"command": "python", "args": "-m"},
        {"command": "python", "args": [1]},
        {"command": "python", "env": []},
        {"command": "python", "env": {"A": 1}},
        {"command": "python", "args": None},
        {"command": "python", "env": None},
    ],
)
def test_a_tool_server_of_an_unknown_shape_is_refused(tmp_path: Path, server: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="MCP config"):
        _prepare(tmp_path, mcp_server=server)

    assert not (tmp_path / "home" / ".gemini").exists()


@_POSIX_ONLY
def test_a_tool_file_saved_as_0644_is_read_and_written_back_private(tmp_path: Path) -> None:
    _inputs(tmp_path)
    config = _private_file(_config(tmp_path), json.dumps({"mcpServers": {"mine": {"command": "x"}}}).encode())
    config.chmod(0o644)

    _prepare(tmp_path)

    assert json.loads(config.read_text())["mcpServers"]["mine"] == {"command": "x"}
    assert config.stat().st_mode & 0o777 == 0o600


def test_the_tool_server_is_written_as_plain_lists_and_dicts(tmp_path: Path) -> None:
    server = {"command": "python", "args": ("-m", "entry"), "env": MappingProxyType({"MOBE_HOME": "x"})}

    _prepare(tmp_path, mcp_server=server)

    assert json.loads(_config(tmp_path).read_text())["mcpServers"]["mobe"] == {
        "command": "python", "args": ["-m", "entry"], "env": {"MOBE_HOME": "x"},
    }


def test_discovery_needs_an_absolute_workspace(tmp_path: Path) -> None:
    home = _store(tmp_path / "home", CONVERSATION)

    with pytest.raises(ValueError, match="absolute"):
        find_agy_conversation([], home=home, before=frozenset(), workspace=Path("work"))


def test_discovery_needs_an_absolute_home(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="absolute"):
        find_agy_conversation([], home=Path("home"), before=frozenset(), workspace=tmp_path / "work")


@_POSIX_ONLY
def test_a_0644_tool_file_with_two_names_is_still_refused(tmp_path: Path) -> None:
    _inputs(tmp_path)
    config = _private_file(_config(tmp_path), b"{}")
    config.chmod(0o644)
    os.link(config, tmp_path / "elsewhere")

    with pytest.raises(ValueError, match="not private"):
        _prepare(tmp_path)


@pytest.mark.parametrize("looping", ["workspace", "conversation", "both", "nothing new"])
def test_a_looping_folder_makes_discovery_ambiguous(tmp_path: Path, looping: str) -> None:
    loop = _loop(tmp_path / "loop")
    refs = () if looping == "nothing new" else (CONVERSATION,)
    home = _store(tmp_path / "home", *refs)
    workspace = tmp_path / "work" if looping == "conversation" else loop
    folder = tmp_path / "work" if looping == "workspace" else loop
    conversations = [AgyConversation(ref, folder) for ref in refs]

    result = find_agy_conversation(conversations, home=home, before=frozenset(), workspace=workspace)

    assert result.status == "ambiguous"


@_NEEDS_DENIAL
def test_an_unreadable_folder_makes_discovery_ambiguous(tmp_path: Path, denied: Path) -> None:
    home = _store(tmp_path / "home", CONVERSATION, THIRD)
    conversations = [AgyConversation(CONVERSATION, tmp_path / "work"), AgyConversation(THIRD, denied)]

    result = find_agy_conversation(conversations, home=home, before=frozenset(), workspace=tmp_path / "work")

    assert result.status == "ambiguous"


def test_a_conversation_store_that_cannot_be_read_is_not_an_empty_one(tmp_path: Path) -> None:
    _inputs(tmp_path)
    _loop(tmp_path / "home" / ".gemini" / "antigravity-cli" / "conversations")

    result = find_agy_conversation([], home=tmp_path / "home", before=frozenset(), workspace=tmp_path / "work")
    with pytest.raises(ValueError, match="conversation store"):
        _prepare(tmp_path)

    assert result.status == "ambiguous"
    assert not _config(tmp_path).exists()


def test_a_user_folder_that_loops_refuses_the_launch(tmp_path: Path, _user_home: Path) -> None:
    _loop(_user_home / ".gemini")

    with pytest.raises(ValueError, match="cannot compare a folder"):
        _prepare(tmp_path)

    assert not (tmp_path / "home" / ".gemini").exists()


@_NEEDS_DENIAL
@pytest.mark.parametrize(
    ("option", "match"), [("home", "member home cannot be checked"), ("native_root", "cannot compare a folder")]
)
def test_an_unreadable_folder_refuses_the_launch(tmp_path: Path, denied: Path, option: str, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        _prepare(tmp_path, **{option: denied})

    assert not (tmp_path / "home" / ".gemini").exists()


def test_agy_in_a_terminal_is_still_refused_by_the_product() -> None:
    declared = support("agy", headless=False, capability=Capability.INTERACTIVE_ATTACH)

    assert declared is not None and declared.level is SupportLevel.UNSUPPORTED
