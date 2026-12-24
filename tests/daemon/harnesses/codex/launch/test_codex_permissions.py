"""What a Codex member terminal may do without asking.

The exact argv of a launch without a permission policy is pinned in ``test_full_access.py``.
"""

import tomllib
from pathlib import Path

import pytest

from mobe.core.edge.adapters.harness.codex import CodexAgentHomeError
from mobe.core.edge.adapters.harness.codex.launch import _validate_codex_native_load, build_codex_launch_inputs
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
    return tmp_path


def config(argv):
    values = [argv[index + 1] for index, arg in enumerate(argv) if arg == "-c"]
    return tomllib.loads("\n".join(values))


def member(root, **options):
    channel = dict(session_ref_file=root / "session-ref", actor="alice", mobe_home=root, state_dir=root)
    return prepare(root, channel=channel, **options)


@pytest.mark.parametrize("permissions,approval", [("ask", "on-request"), ("no-ask-any", "never")])
def test_a_policy_sets_approval_and_keeps_the_sandbox(root, permissions, approval):
    fresh = member(root, permissions=permissions)
    assert fresh.tui_argv[1:5] == ("--ask-for-approval", approval, "--sandbox", "workspace-write")
    resumed = member(root, permissions=permissions, resume="thread-1")
    server = config(resumed.server_argv)
    assert (server["approval_policy"], server["sandbox_mode"]) == (approval, "workspace-write")
    trust = {str(root.resolve()): {"trust_level": "trusted"}}
    for pair in (fresh, resumed):
        assert config(pair.server_argv)["projects"] == config(pair.tui_argv)["projects"] == trust
        mode = config(pair.server_argv)["mcp_servers"]["mobe"].get("default_tools_approval_mode")
        assert mode == ("approve" if permissions == "no-ask-any" else None)
        assert not {"--yolo", "--dangerously-bypass-approvals-and-sandbox"} & {*pair.server_argv, *pair.tui_argv}
    assert not (root / "native" / "config.toml").exists()


@pytest.mark.parametrize("args", [("-a", "untrusted"), ("--approve-for-me",)])
def test_an_approval_choice_typed_by_the_user_wins(root, args):
    pair = member(root, permissions="no-ask-any", args=args)
    assert "never" not in pair.tui_argv
    assert "default_tools_approval_mode" not in config(pair.server_argv)["mcp_servers"]["mobe"]


def test_a_typed_no_ask_flag_stays_refused_under_the_policy(root):
    with pytest.raises(ValueError, match="approvals"):
        member(root, permissions="no-ask-any", args=("-a", "never"))


def test_a_narrowing_policy_is_refused(root):
    with pytest.raises(ValueError, match="do not support"):
        member(root, permissions="no-ask-listed")


def test_a_folder_that_holds_the_users_home_is_never_trusted(root, monkeypatch):
    monkeypatch.setattr(Path, "home", staticmethod(lambda: root / "someone"))
    with pytest.raises(ValueError, match="workspace"):
        member(root, permissions="ask")


def test_only_member_terminals_accept_the_policy_inputs(root):
    spec = HarnessLaunchSpec("codex", "alice", False)
    for options in ({"trusted_workspace": root}, {"approve_mobe_tools": True}):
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
