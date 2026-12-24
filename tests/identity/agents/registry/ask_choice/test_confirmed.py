"""The choice covers what the user confirmed, and a wider answer makes the member ask again."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.agent.registry.ask_choice import (
    ALL_TOOLS_NOW,
    CHANGED_EVENT,
    DENY_REMOVED,
    NOT_CHOSEN,
    OTHER_HARNESS,
    TOOLS_ADDED,
    UNCONFIRMABLE,
    UNREADABLE_CHOICE,
    MemberAskChoices,
    MemberLaunch,
)
from mobe.core.domain.cells.reconcile.policy import (
    REASON_TOOLS_CHANGED_LIST,
    REASON_TOOLS_RULES_UNSUPPORTED,
    REASON_TOOLS_SHIPPED_LIST,
    REASON_TOOLS_UNREADABLE,
    MemberTools,
    member_tools,
)
from mobe.core.runtime.harness.turn_delivery.channel.templates import load_worker_channel_template
from mobe.identity import AgentRegistry
from tests.daemon.cells.member_tools.test_member_tools import cell

HERE = MemberLaunch(Path(__file__).parent)


@pytest.fixture
def store(tmp_path):
    registry = AgentRegistry(tmp_path / "agents.sqlite3", owner="op", machine="node-1")
    registry.create("alpha")
    lines = []
    choices = MemberAskChoices(registry, lambda *event, **fields: lines.append((event, fields)))
    yield SimpleNamespace(registry=registry, choices=choices, lines=lines)
    registry.close()


def any_tool(*allow, deny=()):
    return MemberTools("no-ask-any", allow, tuple(deny), REASON_TOOLS_SHIPPED_LIST)


def listed(*allow, deny=()):
    return MemberTools("no-ask-listed", allow, tuple(deny), REASON_TOOLS_CHANGED_LIST)


UNREADABLE = MemberTools("ask", (), (), REASON_TOOLS_UNREADABLE)
UNSUPPORTED = MemberTools("no-ask-listed", ("Read",), (), REASON_TOOLS_RULES_UNSUPPORTED)


def confirm(store, tools):
    return store.choices.set("alpha", "editor", "claude", ask=False, origin="ipc", confirmed=tools, launch=HERE)


def why(store, now, harness="claude"):
    found = store.choices.asks("alpha", "editor", harness, now, HERE)
    assert bool(found) is found.asks is (found.reason is not None)
    return found.reason


@pytest.mark.parametrize("confirmed,now,reason", [
    (listed("Read"), any_tool("Read"), ALL_TOOLS_NOW),
    (listed("Read"), listed("Read", "Edit"), TOOLS_ADDED),
    (listed("Read"), listed("Edit"), TOOLS_ADDED),
    (listed(), listed("Read"), TOOLS_ADDED),
    (any_tool(deny=["Edit"]), any_tool(), DENY_REMOVED),
    (any_tool(deny=["Edit", "Write"]), any_tool(deny=["Edit"]), DENY_REMOVED),
    (any_tool(deny=["Edit"]), any_tool(deny=["Write"]), DENY_REMOVED),
    (listed("Read", deny=["Edit"]), listed("Read"), DENY_REMOVED),
    (any_tool(deny=["Edit"]), listed("Read"), DENY_REMOVED),
])
def test_a_wider_answer_asks_and_the_choice_holds_again_when_it_is_back(store, confirmed, now, reason):
    confirm(store, confirmed)
    store.lines.clear()
    assert why(store, confirmed) is None
    assert why(store, now) == reason
    assert why(store, confirmed) is None
    assert store.lines == []


@pytest.mark.parametrize("confirmed,now", [
    (any_tool("Read"), listed("Read")),
    (any_tool("Read"), listed("Edit", "Write")),
    (any_tool("Read"), any_tool("Read", "harness_new")),
    (any_tool("Read", "Edit"), any_tool("Read")),
    (listed("Read", "Edit"), listed("Read")),
    (listed("Read", "Edit"), listed("Edit", "Read")),
    (listed("Read"), listed()),
    (any_tool(), any_tool(deny=["Edit"])),
    (listed("Read", deny=["Edit", "Write"]), listed("Read", deny=["Write", "Edit", "Bash"])),
])
def test_a_narrower_or_equal_answer_keeps_the_choice(store, confirmed, now):
    confirm(store, confirmed)
    assert why(store, now) is None


@pytest.mark.parametrize("now", [UNREADABLE, UNSUPPORTED], ids=["unreadable", "unsupported"])
def test_an_answer_nobody_can_confirm_is_neither_stored_nor_used(store, now):
    with pytest.raises(ValueError, match="can confirm"):
        confirm(store, now)
    assert why(store, any_tool()) == NOT_CHOSEN
    confirm(store, any_tool())
    with pytest.raises(ValueError, match="can confirm"):
        confirm(store, now)
    assert why(store, now) == UNCONFIRMABLE
    assert why(store, any_tool()) is None


def test_the_questions_cannot_be_turned_off_without_an_answer(store):
    with pytest.raises(ValueError, match="can confirm"):
        store.choices.set("alpha", "editor", "claude", ask=False, origin="ipc")
    with pytest.raises(ValueError, match="lists of text"):
        confirm(store, MemberTools("no-ask-listed", "Read", (), REASON_TOOLS_CHANGED_LIST))
    assert why(store, any_tool()) == NOT_CHOSEN
    assert store.lines == []


@pytest.mark.parametrize("stored", [
    "'{'", "'{}'", "'[]'", "'null'", "x'ff'", "''",
    """'{"permissions":"ask","allow":[],"deny":[]}'""",
    """'{"permissions":"no-ask-any","allow":[]}'""",
    """'{"permissions":"no-ask-any","allow":[],"deny":"Edit"}'""",
    """'{"permissions":"no-ask-any","allow":[1],"deny":[]}'""",
])
def test_a_confirmation_that_cannot_be_read_asks_and_stays(store, stored):
    confirm(store, any_tool())
    with store.registry._db:
        store.registry._db.execute(f"UPDATE agent_member_ask_choices SET confirmed = {stored}")
    assert why(store, any_tool()) == UNREADABLE_CHOICE
    assert store.registry._db.execute("SELECT count(*) FROM agent_member_ask_choices").fetchone()[0] == 1
    assert confirm(store, any_tool()) is True
    assert why(store, any_tool()) is None


def test_the_other_reasons(store):
    assert why(store, any_tool()) == NOT_CHOSEN
    assert store.choices.asks("nobody", "editor", "claude", any_tool(), HERE).reason == NOT_CHOSEN
    confirm(store, any_tool())
    assert why(store, any_tool(), harness="codex") == OTHER_HARNESS
    with store.registry._db:
        store.registry._db.execute("UPDATE agent_member_ask_choices SET choice = 'yes'")
    assert why(store, any_tool()) == UNREADABLE_CHOICE
    store.registry.close()
    assert why(store, any_tool()) == UNREADABLE_CHOICE


def test_confirming_a_wider_answer_replaces_the_old_one_and_is_logged(store):
    assert confirm(store, listed("Read", "Edit", deny=["Write"])) is True
    assert confirm(store, listed("Edit", "Read", deny=["Write"])) is False
    assert confirm(store, listed("Read", "Edit", "secret-rule")) is True
    assert why(store, listed("secret-rule")) is None
    assert confirm(store, any_tool()) is True
    assert [(event, fields["ask"], fields["tools"]) for event, fields in store.lines] == [
        (("info", "agents", CHANGED_EVENT), False, tools)
        for tools in ("no-ask-listed", "no-ask-listed", "no-ask-any")]
    assert len({fields["toolsDigest"] for _, fields in store.lines}) == 3
    assert "secret-rule" not in repr(store.lines)


def test_an_unknown_reason_cannot_be_confirmed(store):
    with pytest.raises(ValueError, match="can confirm"):
        confirm(store, MemberTools("no-ask-any", (), (), "some-later-reason"))


def test_an_edited_cell_cannot_widen_what_the_user_confirmed(store):
    allow, deny = (list(rules) for rules in load_worker_channel_template("managed-worker").member_rules())

    def now(rules, harness="claude"):
        return member_tools(cell(rules), "w1", harness)

    own = {"allow": ["Read"], "deny": deny}
    confirm(store, now(own))
    assert why(store, now(own)) is None
    assert why(store, now({"allow": allow, "deny": deny})) == ALL_TOOLS_NOW
    assert why(store, now({"deny": deny})) == ALL_TOOLS_NOW
    assert why(store, now(None)) == ALL_TOOLS_NOW
    assert why(store, now({"allow": ["Read"]})) == DENY_REMOVED
    assert why(store, now({"allow": "Read"})) == UNCONFIRMABLE
    assert why(store, now(own)) is None


def test_rules_added_to_a_codex_member_make_it_ask(store):
    empty = member_tools(cell(), "w1", "codex")
    store.choices.set("alpha", "editor", "codex", ask=False, origin="ipc", confirmed=empty, launch=HERE)
    assert why(store, empty, harness="codex") is None
    ruled = member_tools(cell({"allow": ["Read"]}), "w1", "codex")
    assert why(store, ruled, harness="codex") == UNCONFIRMABLE
