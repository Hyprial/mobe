"""Who may let a member run without asking, and what a damaged or older store means."""

import inspect
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from mobe.core.domain.cells.kinds.agent.registry.ask_choice import CHANGED_EVENT, MemberAskChoices, MemberLaunch
from mobe.core.domain.cells.reconcile.policy import MemberTools
from mobe.core.domain.cells.structure import StructureMember
from mobe.identity import AgentRegistry
from mobe.kernel import DaemonRequestError, ipc_errors

ALL = MemberTools("no-ask-any", (), (), "no-list")
HERE = MemberLaunch(Path(__file__).parent)


def asks(choices, actor, member, harness):
    return choices.asks(actor, member, harness, ALL, HERE).asks


@pytest.fixture
def store(tmp_path):
    registry = AgentRegistry(tmp_path / "agents.sqlite3", owner="op", machine="node-1")
    registry.create("alpha")
    lines = []
    choices = MemberAskChoices(registry, lambda *event, **fields: lines.append((event, fields)))
    yield registry, choices, lines
    registry.close()


def test_the_choice_belongs_to_one_member_and_survives_a_restart(store, tmp_path):
    registry, choices, _ = store
    assert asks(choices, "alpha", "editor", "claude") is True
    assert choices.set("alpha", "editor", "claude", ask=False, origin="ipc", confirmed=ALL, launch=HERE) is True
    assert choices.set("alpha", "editor", "claude", ask=False, origin="ipc", confirmed=ALL, launch=HERE) is False
    assert asks(choices, "alpha", "editor", "claude") is False
    assert asks(choices, "alpha", "tester", "claude") is True
    reopened = AgentRegistry(tmp_path / "agents.sqlite3", owner="op", machine="node-1")
    try:
        assert asks(MemberAskChoices(reopened, print), "alpha", "editor", "claude") is False
    finally:
        reopened.close()
    assert choices.set("alpha", "editor", "claude", ask=True, origin="ipc") is True
    assert asks(choices, "alpha", "editor", "claude") is True


@pytest.mark.parametrize("origin", [
    pytest.param("worker", id="agent-tools"), pytest.param("member-relay", id="member-relay"),
    pytest.param("daemon", id="daemon"), pytest.param(None, id="phone-or-in-process"), "unknown",
])
@pytest.mark.parametrize("ask", [True, False])
def test_only_the_local_socket_may_change_it(store, origin, ask):
    _, choices, lines = store
    choices.set("alpha", "editor", "claude", ask=not ask, origin="ipc", confirmed=ALL, launch=HERE)
    lines.clear()
    with pytest.raises(DaemonRequestError) as refused:
        choices.set("alpha", "editor", "claude", ask=ask, origin=origin, confirmed=ALL, launch=HERE)
    assert refused.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    assert asks(choices, "alpha", "editor", "claude") is not ask
    assert lines == []


def test_a_cell_document_has_no_way_in():
    for method in (MemberAskChoices.asks, MemberAskChoices.set):
        assert not {"cell", "params", "document"} & set(inspect.signature(method).parameters)
    assert not {"ask", "asks", "permissions"} & set(StructureMember.__dataclass_fields__)


def test_a_database_without_the_table_opens_and_asks(store, tmp_path):
    registry, choices, _ = store
    with sqlite3.connect(tmp_path / "agents.sqlite3") as raw:
        assert raw.execute(
            "SELECT count(*) FROM sqlite_master WHERE name = 'agent_member_ask_choices'").fetchone() == (0,)
    raw.close()
    assert asks(choices, "alpha", "editor", "claude") is True
    assert registry.require("alpha").actor == "alpha"


@pytest.mark.parametrize("damage", [
    "UPDATE agent_member_ask_choices SET choice = 'yes'",
    "UPDATE agent_member_ask_choices SET choice = x'ff'",
    "ALTER TABLE agent_member_ask_choices RENAME COLUMN choice TO other",
    "DROP TABLE agent_member_ask_choices",
])
def test_an_unreadable_row_means_ask(store, damage):
    registry, choices, _ = store
    choices.set("alpha", "editor", "claude", ask=False, origin="ipc", confirmed=ALL, launch=HERE)
    with registry._db:
        registry._db.execute(damage)
    assert asks(choices, "alpha", "editor", "claude") is True


def test_an_unknown_agent_and_a_closed_store_ask(store):
    registry, choices, _ = store
    choices.set("alpha", "editor", "claude", ask=False, origin="ipc", confirmed=ALL, launch=HERE)
    assert asks(choices, "beta", "editor", "claude") is True
    registry.close()
    assert asks(choices, "alpha", "editor", "claude") is True


def test_the_row_goes_with_the_agent(store):
    registry, choices, _ = store
    choices.set("alpha", "editor", "claude", ask=False, origin="ipc", confirmed=ALL, launch=HERE)
    with registry._db:
        registry._db.execute("DELETE FROM agents WHERE actor = 'alpha'")
    assert registry._db.execute("SELECT count(*) FROM agent_member_ask_choices").fetchone()[0] == 0


def test_every_change_is_logged_with_the_asking_terminal(store):
    _, choices, lines = store
    seen = []

    def terminal_of(pids):
        seen.append(pids)
        return "alpha/tester"

    choices.set("alpha", "editor", "claude", ask=False, origin="ipc", confirmed=ALL, launch=HERE, peer_pid=os.getpid(), terminal_of=terminal_of)
    choices.set("alpha", "editor", "claude", ask=True, origin="ipc")
    assert [event for event, _ in lines] == [("info", "agents", CHANGED_EVENT)] * 2
    on, off = (fields for _, fields in lines)
    assert on == dict(agent="alpha", member="editor", ask=False, tools="no-ask-any",
                      toolsDigest=on["toolsDigest"], launchDigest=on["launchDigest"], permissionOptions=[], cause="requested", askedByPids=list(seen[0]),
                      askedInTerminal="alpha/tester")
    assert on["askedByPids"][:2] == [os.getpid(), os.getppid()]
    assert off == dict(agent="alpha", member="editor", ask=True, tools=None, toolsDigest=None,
                       launchDigest=None, permissionOptions=[], cause="requested", askedByPids=[], askedInTerminal=None)


def test_the_log_never_carries_the_command_line_of_the_asking_process(store):
    _, choices, lines = store
    child = subprocess.Popen([sys.executable, "-c", "input()", "--token=hidden-value"], stdin=subprocess.PIPE)
    try:
        choices.set("alpha", "editor", "claude", ask=False, origin="ipc", confirmed=ALL, launch=HERE, peer_pid=child.pid)
    finally:
        child.communicate(b"\n", timeout=30)
    assert lines[0][1]["askedByPids"][0] == child.pid
    assert "hidden-value" not in repr(lines) and "input()" not in repr(lines)


def test_a_change_that_cannot_be_logged_does_not_happen(store):
    registry, _, _ = store

    def broken(*event, **fields):
        raise OSError("log is full")

    choices = MemberAskChoices(registry, broken)
    with pytest.raises(OSError, match="log is full"):
        choices.set("alpha", "editor", "claude", ask=False, origin="ipc", confirmed=ALL, launch=HERE)
    assert asks(choices, "alpha", "editor", "claude") is True


def test_the_choice_does_not_follow_the_name_to_another_harness(store):
    _, choices, lines = store
    choices.set("alpha", "editor", "claude", ask=False, origin="ipc", confirmed=ALL, launch=HERE)
    assert asks(choices, "alpha", "editor", "codex") is True
    assert asks(choices, "alpha", "editor", "claude") is False
    assert choices.set("alpha", "editor", "codex", ask=True, origin="ipc") is True
    assert asks(choices, "alpha", "editor", "claude") is True
    assert [fields["ask"] for _, fields in lines] == [False, True]


@pytest.mark.parametrize("members,cause", [
    ({"tester": "claude"}, "member-left"), ({}, "member-left"),
    ({"editor": "codex", "tester": "claude"}, "harness-changed"),
])
def test_a_member_that_left_or_changed_harness_asks_even_when_it_comes_back(store, members, cause):
    _, choices, lines = store
    choices.set("alpha", "editor", "claude", ask=False, origin="ipc", confirmed=ALL, launch=HERE)
    lines.clear()
    assert choices.members_changed("alpha", members) == ("editor",)
    assert asks(choices, "alpha", "editor", "claude") is True
    assert lines == [(("info", "agents", CHANGED_EVENT), dict(
        agent="alpha", member="editor", ask=True, tools=None, toolsDigest=None, launchDigest=None,
        permissionOptions=[], cause=cause, askedByPids=[], askedInTerminal=None))]
    assert choices.members_changed("alpha", members) == ()
    assert len(lines) == 1


@pytest.mark.parametrize("harness", ["claude", None], ids=["same", "not-known-yet"])
def test_a_member_that_stayed_keeps_its_choice(store, harness):
    registry, choices, _ = store
    registry.create("beta")
    for actor in ("alpha", "beta"):
        choices.set(actor, "editor", "claude", ask=False, origin="ipc", confirmed=ALL, launch=HERE)
    assert choices.members_changed("alpha", {"editor": harness, "new": "pi"}) == ()
    assert choices.members_changed("alpha", {}) == ("editor",)
    assert asks(choices, "beta", "editor", "claude") is False


def test_a_store_without_choices_has_nothing_to_delete_and_makes_no_table(store):
    registry, choices, lines = store
    assert choices.members_changed("alpha", {}) == ()
    assert registry._db.execute(
        "SELECT count(*) FROM sqlite_master WHERE name = 'agent_member_ask_choices'").fetchone()[0] == 0
    assert lines == []


def test_a_deletion_that_cannot_be_logged_leaves_every_row(store):
    registry, choices, _ = store
    for member in ("editor", "tester"):
        choices.set("alpha", member, "claude", ask=False, origin="ipc", confirmed=ALL, launch=HERE)
    seen = []

    def breaks_on_the_second(*event, **fields):
        seen.append(fields["member"])
        if len(seen) == 2:
            raise OSError("log is full")

    with pytest.raises(OSError, match="log is full"):
        MemberAskChoices(registry, breaks_on_the_second).members_changed("alpha", {})
    assert seen == ["editor", "tester"]
    assert not asks(choices, "alpha", "editor", "claude") and not asks(choices, "alpha", "tester", "claude")
