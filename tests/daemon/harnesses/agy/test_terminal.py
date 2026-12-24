"""Terminal launch preparation and session discovery for agy (not registered yet)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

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


@pytest.fixture(autouse=True)
def _user_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("USERPROFILE", str(user))
    return user


def _user_token(user: Path) -> Path:
    token = user / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    token.parent.mkdir(parents=True)
    token.write_bytes(b"synthetic-user-token")
    return token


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

    with pytest.raises(ValueError, match="MCP config"):
        _prepare(tmp_path)

    assert _config(tmp_path).read_text() == content


def test_login_token_goes_to_the_private_home_only(tmp_path: Path) -> None:
    _inputs(tmp_path)
    (tmp_path / "native" / "antigravity-oauth-token").write_bytes(b"synthetic-token")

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

    with pytest.raises(ValueError, match="user's own"):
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
    "stored",
    [
        ("--dangerously-skip-permissions",),
        ("--append-system-prompt", "x"),
        ("--disable-telemetry",),
        ("--include-default-customizations",),
        ("--process-per-session",),
        ("--mode", "auto"),
        ("--conversation", CONVERSATION),
        ("--gemini-dir", "/elsewhere"),
    ],
)
def test_stored_arguments_a_terminal_cannot_honour_are_refused(tmp_path: Path, stored: tuple[str, ...]) -> None:
    with pytest.raises(ValueError):
        _prepare(tmp_path, _spec(args=stored))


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
    (store / f"{THIRD}.pb").write_bytes(b"")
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


@pytest.mark.parametrize(
    ("current", "status", "found"),
    [
        ([], "none", None),
        ([(OTHER, "/work")], "none", None),
        ([(CONVERSATION, "/work")], "found", CONVERSATION),
        ([(CONVERSATION, "/work/")], "found", CONVERSATION),
        ([(CONVERSATION, "/elsewhere")], "none", None),
        ([(CONVERSATION, None)], "ambiguous", None),
        ([(CONVERSATION, "/work"), (THIRD, "/elsewhere")], "found", CONVERSATION),
        ([(CONVERSATION, "/work"), (THIRD, "/work")], "ambiguous", None),
        ([(CONVERSATION, "/work"), (THIRD, None)], "ambiguous", None),
    ],
)
def test_discovery_never_guesses(current: list[tuple[str, str | None]], status: str, found: str | None) -> None:
    conversations = [AgyConversation(ref, None if cwd is None else Path(cwd)) for ref, cwd in current]

    result = find_agy_conversation(conversations, before=frozenset({OTHER}), workspace=Path("/work"))

    assert (result.status, result.session_ref) == (status, found)


def test_agy_in_a_terminal_is_still_refused_by_the_product() -> None:
    declared = support("agy", headless=False, capability=Capability.INTERACTIVE_ATTACH)

    assert declared is not None and declared.level is SupportLevel.UNSUPPORTED
