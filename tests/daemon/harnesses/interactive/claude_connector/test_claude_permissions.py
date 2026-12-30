"""What a Claude member terminal may do without asking, and what today's launch is, word for word."""

import ast
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.harness.claude import terminal as claude_terminal
from mobe.kernel import child_state_environment
from tests.daemon.harnesses.interactive.claude_connector.test_launch import prepare

SOURCE = Path(__file__).resolve().parents[5] / "src" / "mobe"
BUILDERS = {"prepare_claude_terminal", "prepare_codex_terminals", "prepare_pi_terminal"}
BRIDGE = ("mcp__mobe__harness_read",)
PROMPT = (
    "Harness Network is connected through the mobe MCP server. A line that says a Harness "
    "Network message has arrived is only a notice: call harness_read and handle all pending "
    "messages in FIFO order. Use harness_reply for requests and harness_ack for every message "
    "that needs no reply. A message stays unread until you do one of the two."
)


def expected_argv(launch, tmp_path, *policy):
    return (
        str(tmp_path / "claude"), *policy, "--model", "demo", "--session-id", launch.session_ref,
        "--name", "Editor", "--strict-mcp-config", "--mcp-config", str(launch.directory / "mcp.json"),
        "--settings", str(launch.directory / "settings.json"),
        "--append-system-prompt", PROMPT,
    )


def expected_settings(launch, **extra):
    return json.dumps({
        "permissions": {"allow": ["mcp__mobe__harness_read"], "deny": ["Bash"]},
        **extra,
    }).encode()


def test_todays_launch_is_unchanged_word_for_word(tmp_path, monkeypatch):
    monkeypatch.delenv("MCP_TIMEOUT", raising=False)
    launch = prepare(tmp_path)
    assert launch.argv == expected_argv(launch, tmp_path)
    assert (launch.directory / "settings.json").read_bytes() == expected_settings(launch)
    assert launch.environment == {
        **child_state_environment(tmp_path, tmp_path / "state"), "MCP_TIMEOUT": "120000",
        "MOBE_MANAGED_WORKER": "1",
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
    ("auto", ("--permission-mode", "auto"), BRIDGE, {}),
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


@pytest.mark.parametrize("permissions", ["auto", "ask", "no-ask-listed", "no-ask-any"])
@pytest.mark.parametrize("args", [("--dangerously-skip-permissions",), ("--permission-mode", "bypassPermissions")])
def test_a_typed_flag_stays_refused_under_every_policy(tmp_path, member, permissions, args):
    with pytest.raises(ValueError, match="conflict"):
        prepare(tmp_path, args=args, permissions=permissions, **member)


@pytest.mark.parametrize("args", [
    ("--agents", "{}"), ("--agents={}",), ("--add-dir", "/tmp"), ("--model", "a", "--add-dir=/tmp"),
])
def test_options_that_allow_more_than_the_list_are_refused_with_a_list_only(tmp_path, member, args):
    with pytest.raises(ValueError, match=r"more than the list\. Remove --a.*or let this member ask"):
        prepare(tmp_path, args=args, permissions="no-ask-listed", **member)
    assert not (tmp_path / "state").exists() and not list(member["config_dir"].iterdir())
    for permissions in ("no-ask-any", "ask", None):
        assert args[-1] in prepare(tmp_path, args=args, permissions=permissions, **member).argv


@pytest.mark.parametrize("settings,named", [
    ({"permissions": {"allow": ["Bash"]}}, r"permissions\.allow"),
    ({"permissions": {"additionalDirectories": ["/"]}}, r"permissions\.additionalDirectories"),
    ({"hooks": {"Stop": []}}, "hooks"),
    ({"permissions": []}, "cannot be read"), ("[]", "cannot be read"), ("not json", "cannot be read"),
    ("folder", "cannot be read"), ("link", "cannot be read"),
])
def test_user_settings_that_allow_more_than_the_list_are_refused_with_a_list_only(tmp_path, member, settings, named):
    path = member["config_dir"] / "settings.json"
    damage(path, settings if isinstance(settings, str) else json.dumps(settings))
    with pytest.raises(ValueError, match=rf"settings\.json.* {named}.*or let this member ask"):
        prepare(tmp_path, permissions="no-ask-listed", **member)
    for permissions in ("no-ask-any", "ask", None):
        assert prepare(tmp_path, permissions=permissions, **member)


def test_the_settings_mobe_writes_there_do_not_stop_a_list(tmp_path, member):
    settings = {"model": "demo", "env": {"A": "b"}, "permissions": {"allow": [], "deny": ["Edit"]}, "hooks": {}}
    (member["config_dir"] / "settings.json").write_text(json.dumps(settings))
    assert prepare(tmp_path, permissions="no-ask-listed", **member)


def trusted(member):
    path = member["config_dir"] / ".claude.json"
    projects = json.loads(path.read_bytes()).get("projects", {}) if path.exists() else {}
    return {folder for folder, item in projects.items() if item.get("hasTrustDialogAccepted") is True}


@pytest.fixture
def own(member):
    workspace = member["agent_home"] / "workspace"
    (workspace / ".git").mkdir(mode=0o700, parents=True)
    (workspace / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (workspace / ".git" / "config").write_text("[core]\n\trepositoryformatversion = 0\n\tbare = false\n")
    return member | {"cwd": workspace}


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
    assert [item.name for item in own["config_dir"].iterdir()] == [".claude.json"]


@pytest.mark.parametrize("permissions", ["auto", "ask"])
@pytest.mark.parametrize("name", ["notes.txt", ".claude"])
def test_a_trust_given_to_the_empty_workspace_stays_when_files_appear(tmp_path, own, permissions, name):
    key = own["cwd"].resolve().as_posix()
    assert prepare(tmp_path, permissions=permissions, **own).trust_question_expected is False
    (own["cwd"] / name).mkdir()
    for _ in range(2):
        assert prepare(tmp_path, permissions=permissions, **own).trust_question_expected is False
        assert trusted(own) == {key}


@pytest.mark.parametrize("permissions", ["auto", "ask"])
@pytest.mark.parametrize("name", ["notes.txt", ".claude"])
def test_a_workspace_in_use_is_left_to_the_user(tmp_path, own, permissions, name):
    (own["cwd"] / name).mkdir()
    for _ in range(2):
        assert prepare(tmp_path, permissions=permissions, **own).trust_question_expected is True
    assert not list(own["config_dir"].iterdir())


@pytest.mark.parametrize("used", [False, True])
def test_a_no_ask_trust_of_the_workspace_stays_only_while_it_is_empty(tmp_path, own, used):
    key = own["cwd"].resolve().as_posix()
    prepare(tmp_path, permissions="no-ask-any", **own)
    assert trusted(own) == {key}
    if used:
        (own["cwd"] / "notes.txt").write_text("mine")
    assert prepare(tmp_path, permissions="auto", **own).trust_question_expected is used
    assert trusted(own) == (set() if used else {key})
    (own["cwd"] / "later.txt").write_text("mine")
    assert prepare(tmp_path, permissions="auto", **own).trust_question_expected is used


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


@pytest.fixture(params=["below", "worktree", "below-worktree"])
def moved(member, request):
    """A member in a folder mobe trusted, and the same member in one which that trust covers."""

    repo = member["cwd"]
    (repo / ".git" / "worktrees" / "w").mkdir(parents=True)
    folder = repo / "sub"
    if request.param != "below":
        folder = repo.parent / "tree"
        folder.mkdir()
        (folder / ".git").write_text(f"gitdir: {repo / '.git' / 'worktrees' / 'w'}\n")
        folder = folder / "sub" if request.param == "below-worktree" else folder
    folder.mkdir(exist_ok=True)
    return member, member | {"cwd": folder}


def test_a_trust_mobe_gave_to_a_covering_folder_is_taken_back(tmp_path, moved):
    above, now = moved
    running = prepare(tmp_path, permissions="no-ask-any", **above)
    key, path = above["cwd"].resolve().as_posix(), above["config_dir"] / ".claude.json"
    files = {item: item.read_bytes() for item in running.directory.rglob("*") if item.is_file()}
    state = json.loads(path.read_bytes())
    state["projects"][key]["lastCost"] = 1
    path.write_text(json.dumps({**state, "theme": "dark"}))
    assert prepare(tmp_path, permissions="ask", **now).trust_question_expected is True
    assert json.loads(path.read_bytes()) == {"theme": "dark", "projects": {key: {"lastCost": 1}}}
    assert files == {item: item.read_bytes() for item in running.directory.rglob("*") if item.is_file()}
    prepare(tmp_path, permissions="no-ask-any", **above)
    assert trusted(above) == {key}
    assert prepare(tmp_path, permissions="ask", **now).trust_question_expected is True
    assert trusted(above) == set()


def test_asking_in_mobes_workspace_takes_back_the_trust_of_its_main_checkout(tmp_path, own):
    repo = tmp_path / "user" / "work"
    (repo / ".git" / "worktrees" / "w").mkdir(parents=True)
    shutil.rmtree(own["cwd"] / ".git")
    (own["cwd"] / ".git").write_text(f"gitdir: {repo / '.git' / 'worktrees' / 'w'}\n")
    prepare(tmp_path, permissions="no-ask-any", **(own | {"cwd": repo}))
    assert trusted(own) == {repo.resolve().as_posix()}
    assert prepare(tmp_path, permissions="ask", **own).trust_question_expected is True
    assert trusted(own) == set()


def test_a_trust_the_user_gave_to_a_covering_folder_stays(tmp_path, moved):
    above, now = moved
    key, path = above["cwd"].resolve().as_posix(), above["config_dir"] / ".claude.json"
    path.write_text(json.dumps({"projects": {key: {"hasTrustDialogAccepted": True}}}))
    prepare(tmp_path, permissions="no-ask-any", **above)
    prepare(tmp_path, permissions="no-ask-any", **now)
    assert prepare(tmp_path, permissions="ask", **now).trust_question_expected is False
    assert trusted(above) == {key}


def test_a_trust_beside_or_below_the_folder_stays(tmp_path, member):
    beside, below = member["cwd"].parent / "beside", member["cwd"] / "below"
    beside.mkdir()
    below.mkdir()
    for folder in (beside, below):
        prepare(tmp_path, permissions="no-ask-any", **(member | {"cwd": folder}))
    prepare(tmp_path, permissions="ask", **member)
    assert trusted(member) == {beside.resolve().as_posix(), below.resolve().as_posix()}


@pytest.mark.parametrize("content", ["not json", "entry", "note"])
def test_a_covering_trust_that_cannot_be_taken_back_stops_the_launch(tmp_path, moved, content):
    above, now = moved
    prepare(tmp_path, permissions="no-ask-any", **above)
    path = above["config_dir"] / ".claude.json"
    if content == "note":
        damage(above["config_dir"] / "mobe-folder-trust.json", "not json")
    else:
        entry = json.dumps({"projects": {above["cwd"].resolve().as_posix(): None}})
        damage(path, entry if content == "entry" else content)
    before = path.read_bytes()
    with pytest.raises(ValueError, match="or one that covers it, earlier and cannot take that back"):
        prepare(tmp_path, permissions="ask", **now)
    assert path.read_bytes() == before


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


@pytest.mark.parametrize("content", [
    b"", b"gitdir:", b"nothing here", b"\xff", b"gitdir: /worktrees/x", b"gitdir: ../.git/modules/x",
])
def test_a_git_file_without_a_main_checkout_leaves_the_folder_itself(tmp_path, member, content):
    inside = member["cwd"] / "worktrees" / "w"
    inside.mkdir(parents=True)
    (inside / ".git").write_bytes(content)
    launch = prepare(tmp_path, permissions="no-ask-any", **(member | {"cwd": inside}))
    assert launch.trust_question_expected is False


@pytest.mark.parametrize("permissions", [None, "ask", "no-ask-listed", "no-ask-any"])
def test_a_link_is_followed_once_and_only_under_a_policy(tmp_path, member, permissions):
    link = tmp_path / "link"
    link.symlink_to(member["cwd"])
    launch = prepare(tmp_path, permissions=permissions, **(member | {"cwd": link}))
    folder = link if permissions is None else member["cwd"].resolve()
    assert launch.cwd == folder


@pytest.mark.parametrize("permissions", ["auto", "ask"])
@pytest.mark.parametrize("case", ["link", "linked-home", "dots", "beside", "below", "above"])
def test_only_the_agents_workspace_reached_without_links_is_trusted(tmp_path, own, permissions, case):
    root, link = own["cwd"], tmp_path / "link"
    link.symlink_to(root.parent if case == "linked-home" else root)
    folder = {"link": link, "linked-home": link / "workspace", "dots": own["config_dir"] / ".." / "workspace",
              "beside": root.parent / "beside", "below": root / "below", "above": root.parent}[case]
    folder.mkdir(exist_ok=True)
    launch = prepare(tmp_path, permissions=permissions, **(own | {"cwd": folder}))
    assert launch.trust_question_expected is True and launch.cwd == folder.resolve()
    assert not list(own["config_dir"].iterdir())


@pytest.mark.parametrize("permissions", ["auto", "ask"])
def test_a_workspace_replaced_by_a_link_does_not_vouch_for_its_target(tmp_path, own, permissions):
    root = own["cwd"]
    shutil.rmtree(root)
    root.symlink_to(tmp_path / "user" / "work")
    for folder in (root, tmp_path / "user" / "work"):
        assert prepare(tmp_path, permissions=permissions, **(own | {"cwd": folder})).trust_question_expected is True
    assert not list(own["config_dir"].iterdir())


def test_without_a_policy_nothing_is_judged(tmp_path):
    launch = prepare(tmp_path)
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


@pytest.mark.parametrize("content", ["[]", '{"projects":[]}', "not json", "folder", "link"])
def test_an_unreadable_config_does_not_stop_a_member_that_asks(tmp_path, own, content):
    path = own["config_dir"] / ".claude.json"
    damage(path, content)
    launch = prepare(tmp_path, permissions="ask", **own)
    assert launch.argv == expected_argv(launch, tmp_path)
    assert launch.trust_question_expected is None
    assert [item.name for item in own["config_dir"].iterdir()] == [".claude.json"]
    assert content in ("folder", "link") or path.read_text() == content


DAMAGED = ["[]", '{"projects":[]}', "not json", b"\xff", "folder", "link"]


def damage(path, content):
    path.unlink(missing_ok=True)
    if content == "folder":
        path.mkdir()
    elif content == "link":
        path.symlink_to(path.parent / "elsewhere")
    else:
        path.write_bytes(content if isinstance(content, bytes) else content.encode())


@pytest.mark.parametrize("content", [*DAMAGED, "own-entry"])
def test_a_trust_mobe_gave_and_cannot_take_back_stops_the_launch(tmp_path, member, content):
    prepare(tmp_path, permissions="no-ask-any", **member)
    path, key = member["config_dir"] / ".claude.json", member["cwd"].resolve().as_posix()
    damage(path, json.dumps({"projects": {key: None}}) if content == "own-entry" else content)
    before = len(list((tmp_path / "state").iterdir()))
    with pytest.raises(ValueError, match=r"cannot take that back.*\.claude\.json.*valid JSON"):
        prepare(tmp_path, permissions="ask", **member)
    assert len(list((tmp_path / "state").iterdir())) == before
    assert key in json.loads((member["config_dir"] / "mobe-folder-trust.json").read_bytes())


def test_a_damaged_entry_of_another_folder_does_not_keep_the_trust(tmp_path, member):
    prepare(tmp_path, permissions="no-ask-any", **member)
    path = member["config_dir"] / ".claude.json"
    state = json.loads(path.read_bytes())
    path.write_text(json.dumps({**state, "projects": {**state["projects"], "_": None}}))
    assert prepare(tmp_path, permissions="ask", **member).trust_question_expected is True
    left = json.loads(path.read_bytes())["projects"]
    assert left == {"_": None, member["cwd"].resolve().as_posix(): {}}


def test_a_trust_that_cannot_be_written_away_stops_the_launch(tmp_path, member, monkeypatch):
    prepare(tmp_path, permissions="no-ask-any", **member)
    config, write = member["config_dir"].resolve(), claude_terminal.write_private_file_atomic

    def full(path, *args, **options):
        if path.parent == config:
            raise OSError("disk is full")
        return write(path, *args, **options)

    monkeypatch.setattr(claude_terminal, "write_private_file_atomic", full)
    with pytest.raises(ValueError, match="cannot take that back"):
        prepare(tmp_path, permissions="ask", **member)
    assert trusted(member) == {member["cwd"].resolve().as_posix()}


@pytest.fixture
def full_disk(monkeypatch):
    """Writing ``.claude.json`` fails, before or after the file was replaced."""

    write = claude_terminal.write_private_file_atomic

    def start(landed):
        def failing(target, *args, **options):
            if target.name != ".claude.json" or landed:
                write(target, *args, **options)
            if target.name == ".claude.json":
                raise OSError("disk is full")

        monkeypatch.setattr(claude_terminal, "write_private_file_atomic", failing)

    return SimpleNamespace(start=start, end=lambda: monkeypatch.setattr(
        claude_terminal, "write_private_file_atomic", write))


@pytest.mark.parametrize("landed", [False, True])
def test_the_note_names_only_a_trust_that_was_really_given(tmp_path, member, full_disk, landed):
    key = member["cwd"].resolve().as_posix()
    path, note = member["config_dir"] / ".claude.json", member["config_dir"] / "mobe-folder-trust.json"
    full_disk.start(landed)
    with pytest.raises(ValueError, match="cannot answer"):
        prepare(tmp_path, permissions="no-ask-any", **member)
    full_disk.end()
    assert json.loads(note.read_bytes()) == ({key: True} if landed else {})
    if not landed:
        path.write_text(json.dumps({"projects": {key: {"hasTrustDialogAccepted": True}}}))
    assert prepare(tmp_path, permissions="ask", **member).trust_question_expected is landed
    assert trusted(member) == (set() if landed else {key})


@pytest.mark.parametrize("landed", [False, True])
def test_a_failed_answer_for_the_empty_workspace_does_not_stop_the_start(tmp_path, own, full_disk, landed):
    full_disk.start(landed)
    assert prepare(tmp_path, permissions="auto", **own).trust_question_expected is (not landed)
    assert [item.name for item in own["config_dir"].iterdir()] == ([".claude.json"] if landed else [])


def test_a_config_file_that_became_unreadable_gives_no_answer(tmp_path, own, monkeypatch):
    write = claude_terminal.write_private_file_atomic

    def failing(target, *args, **options):
        if target.name != ".claude.json":
            return write(target, *args, **options)
        target.write_text("not json")
        raise OSError("disk is full")

    monkeypatch.setattr(claude_terminal, "write_private_file_atomic", failing)
    assert prepare(tmp_path, permissions="ask", **own).trust_question_expected is None


def test_auto_leaves_a_folder_the_user_named_to_the_user(tmp_path, own):
    named = own | {"cwd": tmp_path / "named"}
    named["cwd"].mkdir()
    launch = prepare(tmp_path, permissions="auto", **named)
    assert launch.trust_question_expected is True and launch.cwd == named["cwd"].resolve()
    assert trusted(own) == set()


@pytest.mark.parametrize("entry", [{}, {"lastCost": 1}, {"hasTrustDialogAccepted": False}])
def test_auto_leaves_an_entry_the_workspace_already_has(tmp_path, own, entry):
    path = own["config_dir"] / ".claude.json"
    path.write_text(json.dumps({"projects": {own["cwd"].resolve().as_posix(): entry}}))
    before = path.read_bytes()
    assert prepare(tmp_path, permissions="auto", **own).trust_question_expected is True
    assert path.read_bytes() == before


def test_auto_keeps_a_trust_the_user_gave(tmp_path, own):
    named, key = own | {"cwd": tmp_path / "named"}, (tmp_path / "named").resolve().as_posix()
    named["cwd"].mkdir()
    (own["config_dir"] / ".claude.json").write_text(json.dumps({"projects": {key: {"hasTrustDialogAccepted": True}}}))
    assert prepare(tmp_path, permissions="auto", **named).trust_question_expected is False
    assert trusted(own) == {key}


@pytest.mark.parametrize("change", ["no-config", "outside", "home"])
def test_auto_lets_claude_ask_where_mobe_may_not_answer(tmp_path, member, change):
    options = member | {"no-config": {"config_dir": None}, "outside": {"config_dir": member["cwd"]},
                        "home": {"cwd": member["agent_home"].parent.parent}}[change]
    launch = prepare(tmp_path, permissions="auto", **options)
    assert launch.trust_question_expected is (True if change == "home" else None) and "auto" in launch.argv
    assert not list(member["config_dir"].iterdir()) and not (member["cwd"] / ".claude.json").exists()


@pytest.mark.parametrize("content", ["[]", '{"/work":1}', "not json", "folder", "link"])
def test_a_damaged_note_counts_as_a_trust_mobe_gave(tmp_path, own, content):
    named = own | {"cwd": tmp_path / "named"}
    named["cwd"].mkdir()
    note, path = own["config_dir"] / "mobe-folder-trust.json", own["config_dir"] / ".claude.json"
    damage(note, content)
    assert prepare(tmp_path, permissions="ask", **named).trust_question_expected is True
    assert not path.exists()
    with pytest.raises(ValueError, match=r"cannot answer.*mobe-folder-trust\.json"):
        prepare(tmp_path, permissions="no-ask-any", **named)
    path.write_text(json.dumps({"projects": {named["cwd"].resolve().as_posix(): {"hasTrustDialogAccepted": True}}}))
    with pytest.raises(ValueError, match=r"cannot take that back.*mobe-folder-trust\.json"):
        prepare(tmp_path, permissions="ask", **named)
    path.write_text("not json")
    with pytest.raises(ValueError, match=r"cannot take that back.*\.claude\.json"):
        prepare(tmp_path, permissions="ask", **named)
    path.unlink()
    assert prepare(tmp_path, permissions="ask", **own).trust_question_expected is False
    assert trusted(own) == {own["cwd"].resolve().as_posix()}


@pytest.mark.parametrize("content", DAMAGED)
def test_without_a_policy_no_trust_file_is_read(tmp_path, member, content):
    for name in (".claude.json", "mobe-folder-trust.json"):
        damage(member["config_dir"] / name, content)
    paths = {name: member[name] for name in ("cwd", "config_dir", "agent_home")}
    assert prepare(tmp_path, **paths).trust_question_expected is None


def test_an_unknown_policy_is_refused(tmp_path, member):
    with pytest.raises(ValueError, match="unknown"):
        prepare(tmp_path, permissions="bypassPermissions", **member)


def test_only_the_claude_member_launch_passes_a_policy():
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
                given = {word.arg: ast.unparse(word.value) for word in node.keywords if word.arg in inputs}
                assert given == ({"permissions": "'auto'"} if name == "prepare_claude_terminal" else {}), path
    assert BUILDERS <= set(calls)
