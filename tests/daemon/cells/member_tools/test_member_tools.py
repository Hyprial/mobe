"""All tools or only a list: the one answer that is shown and launched."""

import pytest

from mobe.core.domain.cells.model import Cell, CellBinding, CellMember, CellScope
from mobe.core.domain.cells.reconcile.policy import (
    REASON_TOOLS_CHANGED_LIST,
    REASON_TOOLS_NO_LIST,
    REASON_TOOLS_RULES_UNSUPPORTED,
    SHIPPED_ALLOW_LISTS,
    REASON_TOOLS_SHIPPED_LIST,
    REASON_TOOLS_UNREADABLE,
    member_tools,
)
from mobe.core.runtime.harness.turn_delivery.channel.templates import load_worker_channel_template
from mobe.kernel import subject_cell_id
from tests.daemon.cells.runtime.cell_runtime_support import authority_for

ALLOW, DENY = load_worker_channel_template("managed-worker").member_rules()
AGENT = "00000000-0000-4000-8000-000000000001"


def cell(rules=None):
    return Cell(
        cell_id=subject_cell_id("agent", AGENT), kind="agent", authority=authority_for("user:owner1"),
        scope=CellScope.of_org(), binding=CellBinding.subject(AGENT), name="worker",
        members=(CellMember("w1", "harness"),),
        params={"cell.members": {"w1": rules}} if rules is not None else {}, revision=1,
    )


def answer(rules=None, harness="claude", **options):
    return member_tools(cell(rules), "w1", harness, **options)


def test_the_current_default_is_in_the_frozen_list():
    assert frozenset(ALLOW) == SHIPPED_ALLOW_LISTS[-1], "add the new default to SHIPPED_ALLOW_LISTS"


def test_no_shipped_list_was_edited_or_removed():
    assert [len(item) for item in SHIPPED_ALLOW_LISTS[:2]] == [12, 13]
    assert SHIPPED_ALLOW_LISTS[1] - SHIPPED_ALLOW_LISTS[0] == {"mcp__mobe__harness_admit_member"}
    assert all("Bash(mobe:*)" in item for item in SHIPPED_ALLOW_LISTS)


@pytest.mark.parametrize("shipped", SHIPPED_ALLOW_LISTS)
def test_every_shipped_list_in_any_order_means_all_tools(shipped):
    for rules in (sorted(shipped), sorted(shipped, reverse=True)):
        found = answer({"allow": rules, "deny": list(DENY)})
        assert (found.permissions, found.all_tools, found.reason) == ("no-ask-any", True, REASON_TOOLS_SHIPPED_LIST)
        assert (found.allow, found.deny) == (tuple(rules), DENY)


@pytest.mark.parametrize("allow", [
    [*ALLOW, "Edit"], list(ALLOW[:-1]), ["Read"], [], [*ALLOW[:-1], "Bash(git:*)"],
])
def test_any_other_list_is_a_limit(allow):
    found = answer({"allow": allow, "deny": []})
    assert (found.permissions, found.all_tools, found.reason) == ("no-ask-listed", False, REASON_TOOLS_CHANGED_LIST)
    assert found.allow == tuple(allow)


def test_a_changed_deny_list_is_kept_and_does_not_make_the_tools_a_list():
    found = answer({"allow": list(ALLOW), "deny": ["Bash(rm:*)"]})
    assert (found.permissions, found.deny) == ("no-ask-any", ("Bash(rm:*)",))


@pytest.mark.parametrize("rules,deny", [(None, ()), ({}, ()), ({"deny": ["Edit"]}, ("Edit",))])
def test_a_member_without_an_allow_list_has_no_limit(rules, deny):
    found = answer(rules)
    assert (found.permissions, found.allow, found.deny, found.reason) == ("no-ask-any", (), deny, REASON_TOOLS_NO_LIST)


def test_waived_deny_rules_are_neither_shown_nor_launched():
    found = answer({"allow": list(ALLOW), "deny": [*DENY, "Edit"]}, waived_deny=DENY)
    assert found.deny == ("Edit",)


@pytest.mark.parametrize("rules", [
    {"allow": "Edit"}, {"allow": ["Edit", "Edit"]}, {"allow": ["Edit"], "deny": ["Edit"]},
])
def test_a_document_with_problems_keeps_the_member_asking(rules):
    found = answer(rules)
    assert (found.permissions, found.all_tools, found.reason) == ("ask", False, REASON_TOOLS_UNREADABLE)


def test_an_unknown_member_keeps_asking():
    assert member_tools(cell(), "w2", "claude").reason == REASON_TOOLS_UNREADABLE


@pytest.mark.parametrize("harness", ["codex", "pi"])
def test_rules_a_harness_cannot_apply_are_never_dropped(harness):
    assert answer(harness=harness).permissions == "no-ask-any"
    for rules in ({"allow": list(ALLOW), "deny": list(DENY)}, {"deny": ["Edit"]}):
        found = answer(rules, harness=harness)
        assert (found.permissions, found.reason) == ("no-ask-listed", REASON_TOOLS_RULES_UNSUPPORTED)
