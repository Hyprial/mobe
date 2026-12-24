"""The user agreed to this folder and these permissions; what is wider makes the member ask again."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.agent.registry.ask_choice import (
    FOLDER_CHANGED,
    OPTION_WIDER,
    UNCONFIRMABLE_LAUNCH,
    UNREADABLE_CHOICE,
    MemberAskChoices,
    MemberLaunch,
)
from mobe.core.domain.cells.kinds.agent.registry.ask_choice.launch_scope import (
    NO_PERMISSION_OPTIONS,
    OPTION_ALIASES,
    PERMISSION_OPTIONS,
)
from mobe.core.domain.cells.reconcile.policy import MemberTools
from mobe.identity import AgentRegistry
from mobe.kernel.impl.facts.launch_spec import args as validators

ALL = MemberTools("no-ask-any", (), (), "no-list")
ACCEPTED = {
    "claude": validators._CLAUDE_VALUE_OPTIONS | validators._CLAUDE_FLAG_OPTIONS,
    "codex": validators._CODEX_VALUE_ALIASES.keys() | validators._CODEX_FLAG_OPTIONS,
    "pi": validators._HARNESS_ARG_OPTIONS["pi"].keys() - validators._LIFECYCLE_OPTIONS["pi"],
}


@pytest.fixture
def store(tmp_path):
    registry = AgentRegistry(tmp_path / "agents.sqlite3", owner="op", machine="node-1")
    registry.create("alpha")
    lines = []
    choices = MemberAskChoices(registry, lambda *event, **fields: lines.append(fields))
    folder = tmp_path / "work"
    folder.mkdir()

    def agree(harness, *args, folder=folder, full_access=False):
        return choices.set("alpha", "editor", harness, ask=False, origin="ipc", confirmed=ALL,
                           launch=MemberLaunch(folder, args, full_access))

    def why(harness, *args, folder=folder, full_access=False):
        found = choices.asks("alpha", "editor", harness, ALL, MemberLaunch(folder, args, full_access))
        return found.option or found.reason

    yield SimpleNamespace(registry=registry, choices=choices, lines=lines, folder=folder, agree=agree, why=why)
    registry.close()


def test_every_harness_that_can_run_without_asking_has_its_lists():
    able = {harness for harness, permissions in validators._PERMISSION_ARGS if permissions != "ask"}
    assert able == set(PERMISSION_OPTIONS) == set(NO_PERMISSION_OPTIONS) == set(OPTION_ALIASES) == set(ACCEPTED)


@pytest.mark.parametrize("harness", sorted(ACCEPTED))
def test_every_accepted_option_is_on_exactly_one_list(harness):
    aliases, carries, none = OPTION_ALIASES[harness], set(PERMISSION_OPTIONS[harness]), NO_PERMISSION_OPTIONS[harness]
    assert {aliases.get(name, name) for name in ACCEPTED[harness]} == carries | none
    assert not carries & none
    assert set(aliases) <= set(ACCEPTED[harness])


def test_the_ranked_values_are_the_values_the_validator_accepts():
    ranked = PERMISSION_OPTIONS["codex"]
    assert set(ranked["--sandbox"]) == validators._CODEX_SANDBOXES
    assert set(ranked["--ask-for-approval"]) == validators._CODEX_APPROVAL_POLICIES | {"approve-for-me"}


def test_an_option_on_neither_list_makes_the_member_ask(store, monkeypatch):
    store.agree("claude")
    monkeypatch.setattr(validators, "_CLAUDE_FLAG_OPTIONS", validators._CLAUDE_FLAG_OPTIONS | {"--later"})
    assert store.why("claude", "--later") == UNCONFIRMABLE_LAUNCH
    with pytest.raises(ValueError, match="--later carries permission"):
        store.agree("claude", "--later")


@pytest.mark.parametrize("harness,agreed,now,option", [
    ("claude", (), ("--add-dir", "../a"), "--add-dir"),
    ("claude", ("--add-dir", "../a"), ("--add-dir=../a", "--add-dir", "../b"), "--add-dir"),
    ("claude", (), ("--agents", "{}"), "--agents"),
    ("claude", ("--agents", "{}"), ("--agents", '{"x":{}}'), "--agents"),
    ("claude", ("--allowedTools", "Read"), ("--allowed-tools", "Edit"), "--allowedTools"),
    ("claude", ("--disallowedTools", "Edit"), (), "--disallowedTools"),
    ("claude", ("--strict-mcp-config",), (), "--strict-mcp-config"),
    ("claude", (), ("--chrome",), "--chrome"),
    ("claude", ("--permission-mode", "plan"), (), "--permission-mode"),
    ("claude", ("--settings", "a", "--settings", "b"), ("--settings", "b", "--settings", "a"), "--settings"),
    ("codex", (), ("--sandbox", "danger-full-access"), "--sandbox"),
    ("codex", ("-s", "read-only"), (), "--sandbox"),
    ("codex", ("-s", "read-only"), ("--sandbox=workspace-write",), "--sandbox"),
    ("codex", ("-a", "untrusted"), ("-a", "on-request"), "--ask-for-approval"),
    ("codex", ("-a", "on-request"), (), "--ask-for-approval"),
    ("codex", (), ("--approve-for-me",), "--ask-for-approval"),
    ("codex", ("-a", "on-request"), ("--approve-for-me",), "--ask-for-approval"),
    ("pi", (), ("--skill", "/skills/ops"), "--skill"),
    ("pi", ("--skill", "/skills/ops"), ("--skill", "/skills/ops", "--skill", "/skills/other"), "--skill"),
    ("pi", (), ("--approve",), "--approve"),
])
def test_a_wider_start_option_asks_and_is_named(store, harness, agreed, now, option):
    store.agree(harness, *agreed)
    assert store.why(harness, *agreed) is None
    assert store.why(harness, *now) == option
    found = store.choices.asks("alpha", "editor", harness, ALL, MemberLaunch(store.folder, now))
    assert (found.asks, found.reason) == (True, OPTION_WIDER)
    assert store.why(harness, *agreed) is None


@pytest.mark.parametrize("harness,agreed,now", [
    ("claude", ("--add-dir", "../a", "--add-dir", "../b"), ("--add-dir", "../b")),
    ("claude", ("--add-dir", "../a"), ("--add-dir", "../b/../a")),
    ("claude", ("--agents", "{}"), ()),
    ("claude", ("--allowedTools", "Read"), ("--allowed-tools=Read",)),
    ("claude", (), ("--disallowedTools", "Edit", "--strict-mcp-config", "--no-chrome")),
    ("claude", ("--model", "a"), ("--model", "b", "--effort", "high", "--append-system-prompt", "Be brief")),
    ("codex", (), ("--sandbox", "workspace-write")),
    ("codex", ("-s", "danger-full-access"), ("-s", "read-only")),
    ("codex", (), ("-a", "untrusted")),
    ("codex", ("--approve-for-me",), ("-a", "on-request")),
    ("codex", ("--approve-for-me",), ()),
    ("pi", ("--skill", "ops", "--skill", "other"), ("--skill", "./other", "--skill", "other")),
    ("codex", ("--approve-for-me",), ("--approve-for-me", "--approve-for-me")),
    ("codex", (), ("-m", "b", "-c", "model_reasoning_effort=high")),
    ("codex", (), ("-cmodel_reasoning_effort=high",)),
    ("pi", ("--approve",), ()),
    ("pi", (), ("--provider", "openai", "--model=b", "--offline")),
])
def test_something_narrower_equal_or_without_permission_asks_nothing(store, harness, agreed, now):
    store.agree(harness, *agreed)
    assert store.why(harness, *now) is None


def test_leaving_the_codex_sandbox_through_full_access_is_wider(store):
    store.agree("codex")
    assert store.why("codex", full_access=True) == "--sandbox"
    assert store.why("codex", "-s", "workspace-write", full_access=True) is None
    store.agree("codex", full_access=True)
    assert store.why("codex", full_access=True) is store.why("codex") is None


def test_leaving_the_sandbox_approve_for_me_brought_is_wider(store):
    store.agree("codex", "--approve-for-me", full_access=True)
    assert store.why("codex", "--approve-for-me", full_access=True) is None
    typed = ("--approve-for-me", "--sandbox", "danger-full-access")
    assert store.why("codex", *typed, full_access=True) == UNCONFIRMABLE_LAUNCH
    with pytest.raises(ValueError, match="brings its own sandbox"):
        store.agree("codex", *typed)
    assert store.why("codex", full_access=True) == "--sandbox"


@pytest.mark.parametrize("args", [("-a", "never"), ("--dangerously-bypass-approvals-and-sandbox",)])
def test_what_the_codex_launch_refuses_cannot_be_agreed_to(store, args):
    with pytest.raises(ValueError, match="approvals"):
        store.agree("codex", *args)
    store.agree("codex")
    assert store.why("codex", *args) == UNCONFIRMABLE_LAUNCH


@pytest.mark.parametrize("error", [OSError, RuntimeError])
@pytest.mark.parametrize("harness,option", [("claude", "--add-dir"), ("pi", "--skill")])
def test_an_added_folder_that_cannot_be_read_asks(store, monkeypatch, harness, option, error):
    store.agree(harness)
    resolve = Path.resolve

    def broken(path, strict=False):
        if path.name == "loop":
            raise error("too many links")
        return resolve(path, strict)

    monkeypatch.setattr(Path, "resolve", broken)
    assert store.why(harness, option, "loop") == UNCONFIRMABLE_LAUNCH
    with pytest.raises(ValueError, match=f"{option} cannot be read"):
        store.agree(harness, option, "loop")


def test_another_folder_asks_and_a_link_to_the_same_one_does_not(store, tmp_path):
    inner, link = store.folder / "inner", tmp_path / "link"
    inner.mkdir()
    link.symlink_to(store.folder)
    store.agree("claude")
    assert store.why("claude", folder=link) is None
    assert store.why("claude", folder=inner) == FOLDER_CHANGED
    link.unlink()
    link.symlink_to(inner)
    assert store.why("claude", folder=link) == FOLDER_CHANGED
    assert store.why("claude", folder=tmp_path / "gone") == UNCONFIRMABLE_LAUNCH
    assert store.why("claude") is None


def test_an_added_folder_is_followed_to_where_it_leads(store, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(store.folder)
    store.agree("claude", "--add-dir", str(link))
    link.unlink()
    link.symlink_to(tmp_path)
    assert store.why("claude", "--add-dir", str(link)) == "--add-dir"


def test_a_launch_that_cannot_be_read_is_not_agreed_to(store, tmp_path):
    for harness, args, folder in [("claude", ("--no-such",), store.folder), ("claude", (), tmp_path / "gone"),
                                  ("agy", (), store.folder)]:
        with pytest.raises(ValueError):
            store.agree(harness, *args, folder=folder)
    with pytest.raises(ValueError, match="folder and the start options"):
        store.choices.set("alpha", "editor", "claude", ask=False, origin="ipc", confirmed=ALL)
    assert store.lines == []
    store.agree("claude")
    assert store.why("claude", "--no-such") == UNCONFIRMABLE_LAUNCH


@pytest.mark.parametrize("change", [
    {"folder": None}, {"folder": 1}, {"options": None}, {"options": []}, {"options": {}},
    {"options": {"--sandbox": ["wide"], "--ask-for-approval": ["never"]}},
    {"options": {"--sandbox": "read-only", "--ask-for-approval": ["never"]}},
    {"options": {"--sandbox": [1], "--ask-for-approval": ["never"]}},
])
def test_a_row_without_a_readable_folder_and_options_asks(store, change):
    store.agree("codex")
    db = store.registry._db
    stored = json.loads(db.execute("SELECT confirmed FROM agent_member_ask_choices").fetchone()[0])
    kept = {key: value for key, value in {**stored, **change}.items() if value is not None}
    with db:
        db.execute("UPDATE agent_member_ask_choices SET confirmed = ?", (json.dumps(kept),))
    assert store.why("codex") == UNREADABLE_CHOICE


def test_values_are_neither_stored_nor_logged(store):
    secret = '{"x":{"prompt":"hidden-value"}}'
    assert store.agree("claude", "--agents", secret, "--append-system-prompt", "hidden-too") is True
    assert store.agree("claude", "--agents", secret) is False
    assert store.agree("claude", "--agents", secret + " ") is True
    row = store.registry._db.execute("SELECT * FROM agent_member_ask_choices").fetchone()
    assert "hidden" not in repr(tuple(row)) + repr(store.lines)
    assert str(store.folder) not in repr(store.lines)
    first, second = store.lines
    assert first["permissionOptions"] == second["permissionOptions"] == ["--agents"]
    assert first["toolsDigest"] == second["toolsDigest"] and first["launchDigest"] != second["launchDigest"]


def test_a_reset_deletes_every_choice_of_that_agent_only(store):
    store.registry.create("beta")
    launch = MemberLaunch(store.folder)
    for actor, member in (("alpha", "editor"), ("alpha", "tester"), ("beta", "editor")):
        store.choices.set(actor, member, "claude", ask=False, origin="ipc", confirmed=ALL, launch=launch)
    store.lines.clear()
    assert store.choices.agent_reset("alpha") == ("editor", "tester")
    assert [(line["member"], line["ask"], line["cause"]) for line in store.lines] == [
        ("editor", True, "agent-reset"), ("tester", True, "agent-reset")]
    assert store.choices.agent_reset("alpha") == ()
    assert store.choices.asks("alpha", "editor", "claude", ALL, launch).asks
    assert not store.choices.asks("beta", "editor", "claude", ALL, launch).asks
