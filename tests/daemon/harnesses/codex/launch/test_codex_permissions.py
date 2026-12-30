"""What a Codex member terminal may do without asking.

The approval and sandbox arguments of a launch are pinned in ``test_full_access.py``.
"""

import json
from pathlib import Path

import pytest

from mobe.core.edge.adapters.harness.codex import CodexAgentHomeError
from mobe.core.edge.adapters.harness.codex.launch import _validate_codex_native_load, build_codex_launch_inputs
from mobe.core.edge.adapters.harness.codex.launch.inputs import trust_ahead, trust_question_expected
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.harnesses.codex.launch.test_launch_inputs import _responses_for
from tests.daemon.harnesses.codex.launch.test_member_terminals import prepare


@pytest.mark.parametrize("resume", [None, "thread-1"], ids=["start", "resume"])
@pytest.mark.parametrize("args", [
    ("-a", "never"), ("-anever",), ("-a=never",), ("--ask-for-approval", "never"), ("--ask-for-approval=never",),
    ("--dangerously-bypass-approvals-and-sandbox",), ("--yolo",),
    ("-c", 'approval_policy="never"'), ("-c", 'projects={"/"={trust_level="trusted"}}'),
])
def test_a_typed_no_ask_or_trust_flag_is_refused(tmp_path, args, resume):
    with pytest.raises(ValueError):
        prepare(tmp_path, args=args, resume=resume)


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path.parent / "someone"))
    git_root(tmp_path)
    return tmp_path


def git_root(folder):
    (folder / ".git").mkdir()
    (folder / ".git" / "HEAD").write_text("ref: refs/heads/main\n")


@pytest.mark.parametrize("place", ["tree", "main"])
def test_the_refusal_covers_every_folder_codex_loads_settings_from(tmp_path, place):
    main, inner = tmp_path / "main", tmp_path / "tree" / "inner"
    inner.mkdir(parents=True)
    (inner / ".git").mkdir()
    (main / ".git" / "worktrees" / "tree").mkdir(parents=True)
    (tmp_path / "tree" / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'tree'}\n")
    (tmp_path / ".codex").mkdir()
    assert trust_ahead(inner, permissions="no-ask-any", mobe_workspace=False) is True
    (tmp_path / place / ".codex").mkdir()
    with pytest.raises(ValueError, match="own Codex settings"):
        trust_ahead(inner, permissions="no-ask-any", mobe_workspace=False)


@pytest.mark.parametrize("target", ["/worktrees/x", "../.git/modules/x"])
def test_a_git_file_that_names_no_worktree_has_no_main_checkout(tmp_path, target):
    (tmp_path / ".git").write_text(f"gitdir: {target}\n")
    assert trust_ahead(tmp_path, permissions="no-ask-any", mobe_workspace=False) is True


@pytest.mark.parametrize("content", [
    "not toml [", b"\xff", "projects = []", "projects = 1", '[projects]\n"{root}" = 1',
    '[projects."{root}"]\ntrust_level = ""', '[projects."{root}"]\ntrust_level = 1', "folder", "link",
])
def test_a_codex_config_that_cannot_be_read_is_unknown_and_never_stops_the_launch(root, content):
    native = root / "native"
    native.mkdir(mode=0o700)
    path = native / "config.toml"
    if content == "folder":
        path.mkdir()
    elif content == "link":
        path.symlink_to(root / "elsewhere")
    else:
        text = content if isinstance(content, bytes) else content.replace("{root}", root.resolve().as_posix()).encode()
        path.write_bytes(text)
    assert trust_question_expected(root, native) is None


def test_a_damaged_entry_of_another_folder_does_not_hide_the_answer(root):
    native = root / "native"
    native.mkdir(mode=0o700)
    (native / "config.toml").write_text('[projects]\n"/other" = 1\n')
    assert trust_question_expected(root, native) is True


@pytest.mark.parametrize("level,expected", [("trusted", False), ("untrusted", True)])
@pytest.mark.parametrize("place", ["folder", "root"])
def test_only_a_trusted_folder_is_not_asked_about(root, place, level, expected):
    inner, native = root / "inner", root / "native"
    inner.mkdir()
    native.mkdir(mode=0o700)
    entry = json.dumps(str((inner if place == "folder" else root).resolve()))
    (native / "config.toml").write_text(f'[projects.{entry}]\ntrust_level = "{level}"\n')
    assert trust_question_expected(inner, native) is expected


def test_the_answer_for_the_folder_itself_wins_over_the_git_root(root):
    inner, native = root / "inner", root / "native"
    inner.mkdir()
    native.mkdir(mode=0o700)
    (native / "config.toml").write_text("".join(
        f'[projects.{json.dumps(str(folder.resolve()))}]\ntrust_level = "{level}"\n'
        for folder, level in ((root, "trusted"), (inner, "untrusted"))))
    assert trust_question_expected(inner, native) is True


@pytest.mark.parametrize("config", [None, "not toml ["])
def test_codex_does_not_ask_in_a_folder_without_git_or_codex_settings(tmp_path, config):
    native, plain = tmp_path / "native", tmp_path / "above" / "plain"
    native.mkdir(mode=0o700)
    plain.mkdir(parents=True)
    (tmp_path / "above" / ".codex").mkdir()
    if config:
        (native / "config.toml").write_text(config)
    assert trust_question_expected(plain, native) is False
    (plain / ".codex").mkdir()
    assert trust_question_expected(plain, native) is (None if config else True)


def test_settings_above_the_git_root_do_not_count(tmp_path):
    inner = tmp_path / "inner"
    inner.mkdir()
    git_root(inner)
    (tmp_path / ".codex").mkdir()
    assert trust_ahead(inner, permissions="no-ask-any", mobe_workspace=False) is True


def test_only_member_terminals_accept_the_policy_inputs(root):
    spec = HarnessLaunchSpec("codex", "alice", False)
    for options in ({"trusted_workspace": root}, {"approve_mobe_tools": ("harness_read",)}):
        with pytest.raises(ValueError, match="member terminal"):
            build_codex_launch_inputs(spec, {}, **options)


@pytest.mark.parametrize("policy,changes,accepted", [
    ({}, {}, True), (None, {}, False),
    ({}, {"trust_level": "untrusted"}, False), ({}, {"folder": "/"}, False), ({}, {"mode": "auto"}, False),
])
def test_the_load_check_accepts_exactly_the_members_own_values(tmp_path, policy, changes, accepted):
    native, cwd, initialize, config_read, account_read, skills, inputs = _responses_for(tmp_path, provider="openai")
    flags = config_read["layers"][0]["config"]
    folder = changes.get("folder", str(cwd.resolve()))
    flags["projects"] = {folder: {"trust_level": changes.get("trust_level", "trusted")}}
    flags["mcp_servers"]["mobe"]["default_tools_approval_mode"] = changes.get("mode", "approve")

    def check():
        return _validate_codex_native_load(
            initialize=initialize, config_read=config_read, account_read=account_read, skills_list=skills,
            native_root=native, cwd=cwd, model_provider="openai", expected_session_flags=flags, member_policy=policy)

    if accepted:
        assert check().codex_home == str(native)
        return
    with pytest.raises(CodexAgentHomeError, match="not an approved launch input"):
        check()
