"""What a Codex member terminal may do without asking.

The exact argv of a launch without a permission policy is pinned in ``test_full_access.py``.
"""

import itertools
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.agent.registry.ask_choice.launch_scope import (
    MemberLaunch,
    launch_permissions,
    wider_permission,
)
from mobe.core.edge.adapters.harness.codex import CodexAgentHomeError
from mobe.core.edge.adapters.harness.codex.app_server import _thread_execution_params
from mobe.core.edge.adapters.harness.codex.interface import prepare_codex_terminals
from mobe.core.edge.adapters.harness.codex.launch import _validate_codex_native_load, build_codex_launch_inputs
from mobe.core.edge.adapters.harness.codex.launch.inputs import trust_ahead, trust_question_expected
from mobe.kernel import HarnessLaunchSpec, validate_harness_launch_args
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


def config(argv):
    values = [argv[index + 1] for index, arg in enumerate(argv) if arg == "-c"]
    return tomllib.loads("\n".join(values))


def member(root, *, cwd=None, workspace_root=None, args=(), resume=None, **options):
    """The launch ``prepare`` makes, for an agent whose workspace is *root* unless given."""

    roots = SimpleNamespace(native_root=root / "native", projection_root=root / "projection",
                            session_root=root / "sessions", tool_home=root / "home", workspace_root=workspace_root or root)
    for name in ("native", "projection", "sessions", "home"):
        (root / name).mkdir(mode=0o700, exist_ok=True)
    return prepare_codex_terminals(
        HarnessLaunchSpec("codex", "alice", False, args=args), command=("/bin/codex",), cwd=cwd or root,
        context=SimpleNamespace(harness="codex", roots=roots, shared_credential=None, model_provider=None,
                                authority_prepared=False),
        generation_dir=root, environment={"CODEX_HOME": str(root / "native"), "HOME": str(root / "home")},
        interactive_channel=dict(session_ref_file=root / "session-ref", actor="alice", mobe_home=root, state_dir=root),
        session_ref=resume, **options)


@pytest.mark.parametrize("permissions,approval", [("ask", "on-request"), ("no-ask-any", "never")])
def test_a_policy_sets_approval_and_keeps_the_sandbox(root, permissions, approval):
    fresh = member(root, permissions=permissions, mobe_workspace=True)
    assert fresh.tui_argv[1:5] == ("--ask-for-approval", approval, "--sandbox", "workspace-write")
    resumed = member(root, permissions=permissions, mobe_workspace=True, resume="thread-1")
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


APPROVALS = ("untrusted", "on-request", "never", "approve-for-me")
SANDBOXES = ("read-only", "workspace-write", "danger-full-access")


def every_accepted_combination():
    sandboxes = [(), *(("--sandbox", value) for value in SANDBOXES)]
    approvals = [(), *(("-a", value) for value in APPROVALS[:3])]
    flags = [(), ("--approve-for-me",), ("--approve-for-me",) * 2, ("--dangerously-bypass-approvals-and-sandbox",)]
    for parts in itertools.product(sandboxes, approvals, flags):
        args = tuple(word for part in parts for word in part)
        try:
            validate_harness_launch_args("codex", args)
        except ValueError:
            continue
        for full_access in (False, True):
            yield args, full_access


def in_force(execution, approval="approvalPolicy", reviewer="approvalsReviewer", sandbox="sandbox"):
    mode = "approve-for-me" if execution.get(reviewer) == "auto_review" else execution[approval]
    return APPROVALS.index(mode), SANDBOXES.index(execution[sandbox])


def test_the_user_agrees_to_the_sandbox_and_approval_the_launch_really_uses(root):
    known = {}
    for args, full_access in every_accepted_combination():
        launch = MemberLaunch(root, args, full_access)
        options = dict(args=args, full_access=full_access, permissions="no-ask-any")
        try:
            fresh, resumed = member(root, **options), member(root, resume="thread-1", **options)
        except ValueError:
            with pytest.raises(ValueError):
                launch_permissions("codex", launch)
            continue
        if "--approve-for-me" in args and "--sandbox" in args:
            with pytest.raises(ValueError, match="brings its own sandbox"):
                launch_permissions("codex", launch)
            continue
        agreed = launch_permissions("codex", launch)["options"]
        stored = APPROVALS.index(agreed["--ask-for-approval"][0]), SANDBOXES.index(agreed["--sandbox"][0])
        typed = fresh.tui_argv[1:fresh.tui_argv.index("-c")]
        assert in_force(_thread_execution_params(typed)) == stored, (args, full_access)
        server = config(resumed.server_argv)
        assert in_force(server, "approval_policy", "approvals_reviewer", "sandbox_mode") == stored, (args, full_access)
        known[args, full_access] = agreed, stored
    assert len(known) == 28
    for (agreed, before), (now, after) in itertools.product(known.values(), repeat=2):
        wider = after[0] > before[0] or after[1] > before[1]
        assert (wider_permission("codex", agreed, now) is not None) is wider


def test_a_narrowing_policy_is_refused(root):
    with pytest.raises(ValueError, match="do not support"):
        member(root, permissions="no-ask-listed")


def test_a_folder_that_holds_the_users_home_is_never_trusted(root, monkeypatch):
    monkeypatch.setattr(Path, "home", staticmethod(lambda: root / "someone"))
    with pytest.raises(ValueError, match="workspace"):
        member(root, permissions="no-ask-any")


@pytest.mark.parametrize("resume", [None, "thread-1"], ids=["start", "resume"])
def test_asking_in_a_folder_the_user_named_is_todays_launch(root, resume):
    asked, today = member(root, permissions="ask", resume=resume), member(root, resume=resume)
    assert (asked.server_argv, asked.tui_argv, asked.environment) == (
        today.server_argv, today.tui_argv, today.environment)
    assert (asked.trust_question_expected, today.trust_question_expected) == (True, None)


@pytest.mark.parametrize("level", ["trusted", "untrusted"])
def test_an_answer_in_the_agents_own_codex_config_is_kept_at_every_start(root, level):
    """A member terminal never writes the answer itself; it comes with the config mobe projects."""

    projection, native = root / "projection", root / "native"
    projection.mkdir(mode=0o700)
    answer = f'[projects."{root.resolve().as_posix()}"]\ntrust_level = "{level}"\n'
    (projection / "config.toml").write_text(answer)
    (projection / "config.toml").chmod(0o600)
    for _start in range(2):
        pair = member(root, permissions="ask")
        assert pair.trust_question_expected is False
        assert "projects" not in config(pair.server_argv)
        assert (native / "config.toml").read_text() == answer


def test_a_workspace_that_gains_project_settings_loses_trust_at_the_next_launch(root):
    first = member(root, permissions="ask", mobe_workspace=True)
    assert "projects" in config(first.server_argv) and first.trust_question_expected is False
    (root / ".codex").mkdir()
    second = member(root, permissions="ask", mobe_workspace=True)
    assert "projects" not in {**config(second.server_argv), **config(second.tui_argv)}
    assert second.trust_question_expected is True


@pytest.mark.parametrize("permissions", [None, "ask", "no-ask-any"])
def test_a_link_is_followed_once_and_only_under_a_policy(root, permissions):
    link = root / "link"
    link.symlink_to(root)
    pair = member(root, cwd=link, permissions=permissions)
    assert pair.cwd == (None if permissions is None else root.resolve())
    assert pair.client.cwd == (link if permissions is None else root.resolve())


@pytest.mark.parametrize("place", ["root", "main"])
def test_a_workspace_below_a_project_with_settings_is_not_trusted_ahead(tmp_path, monkeypatch, place):
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path.parent / "someone"))
    main, inner = tmp_path / "main", tmp_path / "root" / "inner"
    inner.mkdir(parents=True)
    (main / ".git" / "worktrees" / "w").mkdir(parents=True)
    (tmp_path / "root" / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'w'}\n")
    own = dict(cwd=inner, workspace_root=inner, permissions="ask", mobe_workspace=True)
    assert "projects" in config(member(tmp_path, **own).server_argv)
    (tmp_path / place / ".codex").mkdir()
    pair = member(tmp_path, **own)
    assert "projects" not in {**config(pair.server_argv), **config(pair.tui_argv)}
    assert pair.trust_question_expected is True


@pytest.mark.parametrize("permissions", ["ask", "no-ask-any"])
def test_only_the_agents_workspace_folder_is_mobes_workspace(root, permissions):
    home = root / "agent"
    own, beside, below, link, replaced = (
        home / name for name in ("workspace", "beside", "workspace/below", "link", "replaced"))
    for folder in (home, own, beside, below):
        folder.mkdir()
    link.symlink_to(own)
    replaced.symlink_to(beside)

    def launch(cwd, workspace_root=own, **options):
        return member(root, cwd=cwd, workspace_root=workspace_root, mobe_workspace=True, **options)

    for cwd in (own, link):
        assert launch(cwd, permissions=permissions).cwd == own.resolve()
    for cwd, workspace_root in ((beside, own), (below, own), (home, own), (replaced, replaced), (beside, replaced)):
        with pytest.raises(ValueError, match="not made by mobe"):
            launch(cwd, workspace_root, permissions=permissions)
        assert launch(cwd, workspace_root)


@pytest.mark.parametrize("mobe_workspace", [False, True])
@pytest.mark.parametrize("resume", [None, "thread-1"], ids=["start", "resume"])
def test_no_ask_is_refused_wherever_codex_settings_exist(root, resume, mobe_workspace):
    assert member(root, permissions="no-ask-any", resume=resume, mobe_workspace=mobe_workspace)
    (root / ".codex").mkdir()
    with pytest.raises(ValueError, match=r"own Codex settings, .*\.codex\. .*not checked yet.*Let this member ask, or choose"):
        member(root, permissions="no-ask-any", resume=resume, mobe_workspace=mobe_workspace)
    assert member(root, permissions="ask", resume=resume).trust_question_expected is True
    assert member(root, resume=resume)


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


@pytest.mark.parametrize("content", [b"", b"gitdir:", b"nothing here", b"\xff"])
def test_a_git_file_that_cannot_be_read_refuses_no_ask_only(root, content):
    (root / ".git" / "HEAD").unlink()
    (root / ".git").rmdir()
    (root / ".git").write_bytes(content)
    with pytest.raises(ValueError, match="cannot tell whether.*Let this member ask"):
        member(root, permissions="no-ask-any")
    assert member(root, permissions="ask").trust_question_expected is True
    assert member(root).trust_question_expected is None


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


def test_settings_above_the_git_root_do_not_count(tmp_path):
    inner = tmp_path / "inner"
    inner.mkdir()
    git_root(inner)
    (tmp_path / ".codex").mkdir()
    assert trust_ahead(inner, permissions="no-ask-any", mobe_workspace=False) is True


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
