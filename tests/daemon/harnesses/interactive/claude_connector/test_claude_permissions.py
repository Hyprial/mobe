"""What a Claude member terminal may do without asking, and what today's launch is, word for word."""

import ast
import json
import sys
from pathlib import Path

import pytest

from mobe.kernel import child_state_environment
from tests.daemon.harnesses.interactive.claude_connector.test_launch import prepare

SOURCE = Path(__file__).resolve().parents[5] / "src" / "mobe"
BUILDERS = {"prepare_claude_terminal", "prepare_codex_terminals", "prepare_pi_terminal"}
BRIDGE = ("mcp__mobe__harness_read",)
PROMPT = (
    "Harness Network is connected through the mobe MCP server. When a Harness channel "
    "notification arrives, call harness_read and handle pending messages in FIFO order. "
    "Use harness_reply for requests and harness_ack when no reply is required. "
    "Read the message body from harness_read."
)


def expected_argv(launch, tmp_path, *policy):
    return (
        str(tmp_path / "claude"), *policy, "--model", "demo", "--session-id", launch.session_ref,
        "--name", "Editor", "--strict-mcp-config", "--mcp-config", str(launch.directory / "mcp.json"),
        "--settings", str(launch.directory / "settings.json"),
        "--dangerously-load-development-channels", "server:mobe", "--append-system-prompt", PROMPT,
    )


def expected_settings(launch, **extra):
    def hook(module, *args, **options):
        return [{"type": "command", "command": sys.executable, "args": ["-m", module, *args], **options}]

    recover = hook("fixture.channel", "claude-channel-recover", "--signal-path", str(launch.directory / "recover"))
    turns = launch.directory / "turns"
    return json.dumps({
        "permissions": {"allow": ["mcp__mobe__harness_read"], "deny": ["Bash"]},
        "hooks": {
            "SessionStart": [{"matcher": "startup|resume|clear|compact", "hooks": recover}],
            "UserPromptSubmit": [{"hooks": hook("fixture.pulse", "--signal-dir", str(turns / "start"), timeout=5)}],
            "Stop": [{"hooks": hook("fixture.pulse", "--signal-dir", str(turns), timeout=5)}],
            "StopFailure": [{"hooks": recover}],
        },
        **extra,
    }).encode()


def test_todays_launch_is_unchanged_word_for_word(tmp_path):
    launch = prepare(tmp_path)
    assert launch.argv == expected_argv(launch, tmp_path)
    assert (launch.directory / "settings.json").read_bytes() == expected_settings(launch)
    assert launch.environment == {
        **child_state_environment(tmp_path, tmp_path / "state"), "MOBE_MANAGED_WORKER": "1",
        "MOBE_WORKER_ACTOR": "agent-a", "MOBE_WORKER_SESSION_REF_FILE": str(launch.directory / "session-ref"),
    }
    assert not list(tmp_path.rglob(".claude.json"))


@pytest.mark.parametrize("args", [
    ("--dangerously-skip-permissions",), ("--allow-dangerously-skip-permissions",),
    ("--permission-mode", "bypassPermissions"), ("--permission-mode=dontAsk",), ("--permission-mode", "acceptEdits"),
    ("--setting-sources", "user"), ("--settings", '{"skipDangerousModePermissionPrompt":true}'),
    ("--allowed-tools", "Bash"), ("--disallowedTools", "Read"),
])
def test_a_typed_permission_flag_is_refused(tmp_path, args):
    with pytest.raises(ValueError):
        prepare(tmp_path, args=args)
    assert not (tmp_path / "state").exists()


@pytest.fixture
def member(tmp_path, monkeypatch):
    user = tmp_path / "user"
    agent, workspace = user / "agents" / "a", user / "work"
    config = agent / "native"
    for directory in (user, agent.parent, agent, config, workspace):
        directory.mkdir(mode=0o700)
    (user / ".claude.json").write_text("{}")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: user))
    return dict(cwd=workspace, agent_home=agent, config_dir=config, disallowed_tools=("Bash",))


@pytest.mark.parametrize("permissions,policy,allowed,extra", [
    ("ask", (), BRIDGE, {}),
    ("no-ask-listed", ("--permission-mode", "dontAsk", "--setting-sources", "user"), BRIDGE, {}),
    ("no-ask-any", ("--dangerously-skip-permissions",), BRIDGE, {"skipDangerousModePermissionPrompt": True}),
])
def test_a_policy_adds_only_its_own_flags_and_keeps_deny_rules(tmp_path, member, permissions, policy, allowed, extra):
    launch = prepare(tmp_path, permissions=permissions, allowed_tools=allowed, **member)
    assert launch.argv == expected_argv(launch, tmp_path, *policy)
    assert (launch.directory / "settings.json").read_bytes() == expected_settings(launch, **extra)


@pytest.mark.parametrize("allowed", [(), BRIDGE, (*BRIDGE, "Bash(mobe:*)"), ("Read",)])
@pytest.mark.parametrize("permissions,flag", [
    ("no-ask-any", "--dangerously-skip-permissions"), ("no-ask-listed", "dontAsk"),
])
def test_the_caller_decides_and_deny_rules_hold_either_way(tmp_path, member, permissions, flag, allowed):
    launch = prepare(tmp_path, permissions=permissions, allowed_tools=allowed, **member)
    assert {"--dangerously-skip-permissions", "dontAsk"} & {*launch.argv} == {flag}
    settings = json.loads((launch.directory / "settings.json").read_bytes())
    assert settings["permissions"] == {"allow": list(allowed), "deny": ["Bash"]}


@pytest.mark.parametrize("permissions", ["ask", "no-ask-listed", "no-ask-any"])
@pytest.mark.parametrize("args", [("--dangerously-skip-permissions",), ("--permission-mode", "bypassPermissions")])
def test_a_typed_flag_stays_refused_under_every_policy(tmp_path, member, permissions, args):
    with pytest.raises(ValueError, match="conflict"):
        prepare(tmp_path, args=args, permissions=permissions, **member)


def trusted(member):
    path = member["config_dir"] / ".claude.json"
    projects = json.loads(path.read_bytes()).get("projects", {}) if path.exists() else {}
    return {folder for folder, item in projects.items() if item.get("hasTrustDialogAccepted") is True}


@pytest.fixture
def own(member):
    workspace = member["agent_home"] / "workspace"
    (workspace / ".git").mkdir(mode=0o700, parents=True)
    return member | {"cwd": workspace, "mobe_workspace": True}


def test_trust_is_one_key_in_the_agents_own_config(tmp_path, own):
    path = own["config_dir"] / ".claude.json"
    path.write_text(json.dumps({"theme": "dark", "projects": {"/other": {"x": 1}}}))
    launch = prepare(tmp_path, permissions="ask", **own)
    assert json.loads(path.read_bytes()) == {"theme": "dark", "projects": {
        "/other": {"x": 1}, own["cwd"].resolve().as_posix(): {"hasTrustDialogAccepted": True}}}
    assert (launch.project_settings_read, launch.trust_question_expected) == (True, False)
    written = path.read_bytes()
    prepare(tmp_path, permissions="ask", **own)
    assert path.read_bytes() == written
    assert (tmp_path / "user" / ".claude.json").read_text() == "{}"


def test_a_workspace_that_gains_project_settings_is_asked_about_again(tmp_path, own):
    key = own["cwd"].resolve().as_posix()
    assert prepare(tmp_path, permissions="ask", **own).trust_question_expected is False
    assert trusted(own) == {key}
    (own["cwd"] / ".claude").mkdir()
    assert prepare(tmp_path, permissions="ask", **own).trust_question_expected is True
    assert trusted(own) == set()
    path = own["config_dir"] / ".claude.json"
    path.write_text(json.dumps({"projects": {key: {"hasTrustDialogAccepted": True}}}))
    assert prepare(tmp_path, permissions="ask", **own).trust_question_expected is False
    assert trusted(own) == {key}


def test_a_folder_the_user_named_is_never_trusted_ahead_when_asking(tmp_path, member):
    launch = prepare(tmp_path, permissions="ask", **member)
    assert launch.trust_question_expected is True
    assert not list(member["config_dir"].iterdir())
    key = member["cwd"].resolve().as_posix()
    path = member["config_dir"] / ".claude.json"
    path.write_text(json.dumps({"projects": {key: {"hasTrustDialogAccepted": True}}}))
    before = path.read_bytes()
    assert prepare(tmp_path, permissions="ask", **member).trust_question_expected is False
    assert path.read_bytes() == before


@pytest.mark.parametrize("permissions,read", [("no-ask-any", True), ("no-ask-listed", False)])
def test_no_ask_trusts_ahead_and_asking_again_takes_that_back(tmp_path, member, permissions, read):
    (member["cwd"] / ".claude").mkdir()
    launch = prepare(tmp_path, permissions=permissions, **member)
    assert (launch.project_settings_read, launch.trust_question_expected) == (read, False)
    assert trusted(member) == {member["cwd"].resolve().as_posix()}
    assert prepare(tmp_path, permissions="ask", **member).trust_question_expected is True
    assert trusted(member) == set()


@pytest.mark.parametrize("worktree", [False, True])
def test_a_question_is_expected_where_claude_looks_trust_up_elsewhere(tmp_path, member, worktree):
    main = tmp_path / "user" / "main"
    if worktree:
        (main / ".git" / "worktrees" / "w").mkdir(parents=True)
        (member["cwd"] / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'w'}\n")
        root = main
    else:
        (member["cwd"] / ".git").mkdir()
        root, inner = member["cwd"], member["cwd"] / "inner"
        inner.mkdir()
        member = member | {"cwd": inner}
    assert prepare(tmp_path, permissions="no-ask-any", **member).trust_question_expected is True
    path = member["config_dir"] / ".claude.json"
    path.write_text(json.dumps({"projects": {root.resolve().as_posix(): {"hasTrustDialogAccepted": True}}}))
    assert prepare(tmp_path, permissions="ask", **member).trust_question_expected is False


def test_a_folder_outside_the_agents_home_is_not_mobes_workspace(tmp_path, member):
    with pytest.raises(ValueError, match="not made by mobe"):
        prepare(tmp_path, permissions="ask", mobe_workspace=True, **member)


def test_without_a_policy_nothing_is_judged(tmp_path):
    launch = prepare(tmp_path, mobe_workspace=True)
    assert (launch.project_settings_read, launch.trust_question_expected) == (True, None)


@pytest.mark.parametrize("changes", [
    {"config_dir": None}, {"agent_home": None}, {"config_dir": "user"}, {"config_dir": "user/agents/a"},
    {"cwd": "user"}, {"cwd": "."}, {"cwd": "user/agents/a"},
])
def test_a_foreign_config_or_a_wider_folder_is_refused(tmp_path, member, changes):
    paths = {name: value and tmp_path / value for name, value in changes.items()}
    with pytest.raises(ValueError):
        prepare(tmp_path, permissions="no-ask-any", **(member | paths))
    assert (tmp_path / "user" / ".claude.json").read_text() == "{}"
    assert not (member["config_dir"] / ".claude.json").exists()


@pytest.mark.parametrize("content", ["[]", '{"projects":[]}', "not json"])
def test_an_unreadable_config_is_left_alone(tmp_path, member, content):
    path = member["config_dir"] / ".claude.json"
    path.write_text(content)
    with pytest.raises(ValueError):
        prepare(tmp_path, permissions="no-ask-any", **member)
    assert path.read_text() == content
    assert not list((tmp_path / "state").iterdir())


@pytest.mark.parametrize("content", ["[]", '{"projects":[]}', "not json"])
def test_an_unreadable_config_does_not_stop_a_member_that_asks(tmp_path, own, content):
    path = own["config_dir"] / ".claude.json"
    path.write_text(content)
    launch = prepare(tmp_path, permissions="ask", **own)
    assert launch.argv == expected_argv(launch, tmp_path)
    assert launch.trust_question_expected is None
    assert [item.name for item in own["config_dir"].iterdir()] == [".claude.json"]
    assert path.read_text() == content


def test_an_unknown_policy_is_refused(tmp_path, member):
    with pytest.raises(ValueError, match="unknown"):
        prepare(tmp_path, permissions="bypassPermissions", **member)


def test_no_caller_passes_a_permission_policy_yet():
    inputs = ("permissions", "mobe_workspace", "trusted_workspace", "approve_mobe_tools")
    wrapper = SOURCE / "core/edge/adapters/harness/codex/interface/__init__.py"
    calls = []
    for path in SOURCE.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if not any(name in text for name in (*BUILDERS, "build_codex_launch_inputs")):
            continue
        for node in ast.walk(ast.parse(text)):
            name = getattr(node.func, "id", None) if isinstance(node, ast.Call) else None
            if name in BUILDERS or name == "build_codex_launch_inputs" and path != wrapper:
                calls.append(name)
                assert not [item for item in inputs if item in ast.unparse(node)], path
    assert BUILDERS <= set(calls)
